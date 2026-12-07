# -*- coding: utf-8 -*-
"""好材料IR通知のバックテスト(設計書 §9)。

    .venv/bin/python -m backtest.ir_backtest --from 2026-10-17 --to 2027-01-16

通知対象と判定された引け後IRが、翌営業日の寄り付きでギャップアップしているかを測る。
売買の検証ではなく情報の検証なので、売買コストは引かない。
"""
import argparse
import csv
import glob
import json
import os
import statistics
import sys
from datetime import datetime, time as dtime, timedelta

from backtest import prices
from collector import ir_filter
from collector.sources.edinet import JST

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IR_DIR = os.path.join(_ROOT, "data", "ir_judgments")
OUT_DIR = os.path.join(_ROOT, "backtest", "out")
TOPIX_CODE = "13060"
FULL_PERIOD_DAYS = 91  # これ未満の期間は「暫定」

GROUP_NOTIFY = "通知対象"
GROUP_WEAK = "好材料・弱"
GROUP_CONTROL = "対照群"
_GROUP_RANK = {GROUP_NOTIFY: 0, GROUP_WEAK: 1, GROUP_CONTROL: 2}

CSV_COLUMNS = ["group", "timing", "code", "company", "category", "strength", "strength_source",
               "published_at", "base_date", "reaction_date", "base_close", "reaction_open",
               "reaction_close", "r5_date", "r5_close", "gap", "oc", "hold5", "excess_gap",
               "excess_oc", "excess_hold5", "ids", "titles"]


def load_records(date_from=None, date_to=None, exclude_config=None):
    recs = []
    for path in sorted(glob.glob(os.path.join(IR_DIR, "*.jsonl"))):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                if r.get("status") != "judged":
                    continue
                if exclude_config and ir_filter.is_excluded_company(r.get("company") or "", exclude_config):
                    continue  # 判定後に除外対象へ加えた銘柄(TOKYO PRO Market等)を集計から外す
                d = r["published_at"][:10]
                if date_from and d < date_from:
                    continue
                if date_to and d > date_to:
                    continue
                recs.append(r)
    return recs


def group_of(rec, min_strength):
    if rec["judgement"] == "positive":
        return GROUP_NOTIFY if rec["strength"] >= min_strength else GROUP_WEAK
    return GROUP_CONTROL


def to_code5(code4):
    return code4 + "0" if len(code4) == 4 else code4


def classify(published_at):
    """§9.3。(timing, base, R) を返す。日付が決まらなければ None を含む。"""
    p = datetime.strptime(published_at[:19], "%Y-%m-%dT%H:%M:%S")
    d = p.date()
    t = p.time()
    if prices.is_trading_day(d) and dtime(9, 0) <= t < dtime(15, 30):
        return "intraday", prices.prev_trading_day_or_same(d - timedelta(days=1)), d
    if prices.is_trading_day(d) and t < dtime(9, 0):
        return "after_close", prices.prev_trading_day_or_same(d - timedelta(days=1)), d
    return "after_close", prices.prev_trading_day_or_same(d), prices.next_trading_day(d)


def _val(day, code5, field):
    if day is None:
        return None
    row = prices.bars_on(day).get(code5)
    if not row:
        return None
    v = row.get(field)
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ratio(a, b):
    if a is None or b is None or b == 0:
        return None
    return a / b - 1


def _diff(a, b):
    if a is None or b is None:
        return None
    return a - b


def measure(code5, base, R):
    """1銘柄の gap / oc / hold5 と使った価格を返す。"""
    R5 = prices.next_trading_day(R, 4) if R else None
    base_close = _val(base, code5, "AdjC")
    r_open = _val(R, code5, "AdjO")
    r_close = _val(R, code5, "AdjC")
    r5_close = _val(R5, code5, "AdjC")
    return {
        "r5_date": R5, "base_close": base_close, "reaction_open": r_open,
        "reaction_close": r_close, "r5_close": r5_close,
        "gap": _ratio(r_open, base_close), "oc": _ratio(r_close, r_open),
        "hold5": _ratio(r5_close, r_open),
    }


def build_trades(records, min_strength):
    """§9.3。(code, R) が同じレコードを1取引にまとめて返す。"""
    merged = {}
    for rec in records:
        timing, base, R = classify(rec["published_at"])
        key = (rec["code"], R, timing)
        merged.setdefault(key, {"timing": timing, "base": base, "R": R, "recs": []})["recs"].append(rec)

    trades = []
    for (code, R, timing), m in merged.items():
        recs = sorted(m["recs"], key=lambda r: r["published_at"])
        group = min((group_of(r, min_strength) for r in recs), key=lambda g: _GROUP_RANK[g])
        top = max(recs, key=lambda r: r["strength"])
        code5 = to_code5(code)
        stock = measure(code5, m["base"], R)
        topix = measure(TOPIX_CODE, m["base"], R)
        trade = {
            "group": group, "timing": timing, "code": code, "company": recs[0]["company"],
            "category": top["category"], "strength": top["strength"],
            "strength_source": top["strength_source"], "published_at": recs[0]["published_at"],
            "base_date": m["base"], "reaction_date": R,
            "ids": " | ".join(r["id"] for r in recs), "titles": " | ".join(r["title"] for r in recs),
        }
        trade.update(stock)
        for k in ("gap", "oc", "hold5"):
            trade["excess_" + k] = _diff(stock[k], topix[k])
        trades.append(trade)
    trades.sort(key=lambda t: t["published_at"])
    return trades


def stats(trades):
    valid = [t for t in trades if t["gap"] is not None]
    missing = len(trades) - len(valid)
    n = len(valid)
    if n == 0:
        return {"n": 0, "missing": missing}

    def mean(key):
        vals = [t[key] for t in valid if t[key] is not None]
        return sum(vals) / len(vals) if vals else None

    gaps = [t["gap"] for t in valid]
    return {
        "n": n, "missing": missing,
        "mean_gap": sum(gaps) / n, "median_gap": statistics.median(gaps),
        "win_rate": sum(1 for g in gaps if g > 0) / float(n),
        "mean_excess_gap": mean("excess_gap"), "mean_oc": mean("oc"), "mean_hold5": mean("hold5"),
    }


def verdict(s):
    """§9.5 の合格判定。"""
    if s["n"] == 0:
        return "データ不足"
    ok_gap = s["mean_gap"] >= 0.01
    ok_win = s["win_rate"] >= 0.55
    if s["n"] >= 100 and ok_gap and ok_win:
        return "合格"
    if s["n"] < 100 and ok_gap and ok_win:
        return "データ不足"
    return "不合格"


def _pct(v):
    return "-" if v is None else "{:+.2f}%".format(v * 100)


def _row(label, s):
    if s["n"] == 0:
        return "{:<24} N=0 (price_missing {})".format(label, s["missing"])
    weak = " (N<30: 統計的に弱い)" if s["n"] < 30 else ""
    return "{:<24} N={:<4} 平均gap {:>8} 中央値 {:>8} 勝率 {:>5.1f}% 超過gap {:>8} oc {:>8} hold5 {:>8} missing {}{}".format(
        label, s["n"], _pct(s["mean_gap"]), _pct(s["median_gap"]), s["win_rate"] * 100,
        _pct(s["mean_excess_gap"]), _pct(s["mean_oc"]), _pct(s["mean_hold5"]), s["missing"], weak)


def _fmt_csv(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return "{:.4f}".format(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


def write_csv(trades, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLUMNS)
        for t in trades:
            w.writerow([_fmt_csv(t.get(c)) for c in CSV_COLUMNS])


def report(trades, records, date_from, date_to, min_strength):
    first = min(r["published_at"][:10] for r in records)
    last = max(r["published_at"][:10] for r in records)
    span = (datetime.strptime(last, "%Y-%m-%d") - datetime.strptime(first, "%Y-%m-%d")).days + 1
    provisional = span < FULL_PERIOD_DAYS
    models = {}
    for r in records:
        models[r.get("model")] = models.get(r.get("model"), 0) + 1
    print("期間 {}〜{}({}日){} / 判定 {}件 / 取引 {}件 / 通知の強度下限 {}".format(
        first, last, span, " 【暫定】" if provisional else "", len(records), len(trades), min_strength))
    print("モデル別: " + ", ".join("{} {}".format(k, v) for k, v in sorted(models.items(), key=lambda x: str(x[0]))))
    print("")
    print("■ グループ × timing")
    for timing in ("after_close", "intraday"):
        for g in (GROUP_NOTIFY, GROUP_WEAK, GROUP_CONTROL):
            sub = [t for t in trades if t["group"] == g and t["timing"] == timing]
            print(_row("{} {}".format(g, timing), stats(sub)))
    main = [t for t in trades if t["group"] == GROUP_NOTIFY and t["timing"] == "after_close"]
    print("")
    print("■ 通知対象 × after_close 強度別")
    for s in (3, 2):
        print(_row("強度{}".format(s), stats([t for t in main if t["strength"] == s])))
    print("")
    print("■ 通知対象 × after_close カテゴリ別")
    for cat in sorted(set(t["category"] for t in main)):
        print(_row(cat, stats([t for t in main if t["category"] == cat])))

    s = stats(main)
    ctrl = stats([t for t in trades if t["group"] == GROUP_CONTROL and t["timing"] == "after_close"])
    print("")
    if s["n"] and ctrl["n"]:
        print("参考: 通知対象 − 対照群 の平均gap差 {}".format(_pct(s["mean_gap"] - ctrl["mean_gap"])))
    v = verdict(s)
    print("判定: {}(N={}, 平均ギャップ={}, 勝率={}){}".format(
        v, s["n"], _pct(s.get("mean_gap")),
        "-" if not s["n"] else "{:.1f}%".format(s["win_rate"] * 100),
        " (暫定)" if provisional else ""))


def main():
    parser = argparse.ArgumentParser(description="好材料IR通知のバックテスト")
    parser.add_argument("--from", dest="date_from", default=None)
    parser.add_argument("--to", dest="date_to", default=None)
    args = parser.parse_args()

    prices.load_dotenv()
    config = ir_filter.load_config()
    min_strength = config["notify_min_strength"]
    records = load_records(args.date_from, args.date_to, exclude_config=config)
    if not records:
        print("判定済みのレコードが無い")
        sys.exit(1)
    trades = build_trades(records, min_strength)
    report(trades, records, args.date_from, args.date_to, min_strength)
    path = os.path.join(OUT_DIR, "ir_trades_{}.csv".format(datetime.now(JST).strftime("%Y%m%d")))
    write_csv(trades, path)
    print("CSV: {}".format(os.path.relpath(path, _ROOT)))


if __name__ == "__main__":
    main()
