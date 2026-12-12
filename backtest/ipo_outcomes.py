# -*- coding: utf-8 -*-
"""IPOの初値・上場後騰落の後計算(設計書: docs/設計書_IPO通知.md §7.2)。ローカル専用。

    .venv/bin/python -m backtest.ipo_outcomes

data/ipo/listings.jsonl の上場済み銘柄について J-Quants から日足を取り、backtest/out/ipo_outcomes.csv を出す。
売買ルールの検証ではなく、将来の検証材料を揃えるためのもの(合格基準は無い)。

- 初値騰落率は公開価格と比べるので調整前の O を使う
- 初値後の騰落は調整済みの AdjO / AdjC 同士で計算する(両者を混ぜない)
"""
import csv
import os
import statistics
from collections import Counter
from datetime import datetime, timedelta

from backtest import prices
from collector import ipo_notify, ipo_store
from collector.ipo_run import load_config
from collector.sources.edinet import JST

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(_ROOT, "backtest", "out", "ipo_outcomes.csv")
FETCH_DAYS = 20      # 上場日から何日分の日足を取るか(5営業日後まで足りる)
MAX_N = 5            # d1〜d5
MIN_N_RELIABLE = 30

COLUMNS = (["code", "company", "market", "listing_date", "offer_price", "basis", "absorb_oku", "mcap_oku",
            "sell_ratio", "tier", "upper_decided", "same_day_count", "lead_manager", "days_to_first",
            "first_date", "first_price", "first_return", "d0_close_ret"]
           + ["d{}_close_ret".format(n) for n in range(1, MAX_N + 1)]
           + ["first_day_upper_limit"])


def compute_outcome(rec, bars):
    """1銘柄の初値・騰落(dict)。初値が見つからなければ初値系の値は None。"""
    rows = [r for r in bars if (r.get("Date") or "") >= rec["listing_date"]]
    out = {"days_to_first": None, "first_date": None, "first_price": None, "first_return": None,
           "d0_close_ret": None, "first_day_upper_limit": None, "basis": None}
    for n in range(1, MAX_N + 1):
        out["d{}_close_ret".format(n)] = None
    idx = None
    for i, r in enumerate(rows):
        if r.get("O") is not None and (r.get("Vo") or 0) > 0:
            idx = i
            break
    if idx is None:
        return out
    first = rows[idx]
    out["days_to_first"] = idx
    out["first_date"] = first["Date"]
    out["first_price"] = first["O"]
    base = rec.get("offer_price")
    out["basis"] = "offer"
    if base is None:
        base = rec.get("reference_price")
        out["basis"] = "reference" if base is not None else None
    if base:
        out["first_return"] = first["O"] / float(base) - 1
    adj_o = first.get("AdjO")
    if adj_o:
        if first.get("AdjC") is not None:
            out["d0_close_ret"] = first["AdjC"] / adj_o - 1
        for n in range(1, MAX_N + 1):
            if idx + n < len(rows) and rows[idx + n].get("AdjC") is not None:
                out["d{}_close_ret".format(n)] = rows[idx + n]["AdjC"] / adj_o - 1
    out["first_day_upper_limit"] = str(first.get("UL")) == "1"
    return out


def build_rows(records, cfg, today, fetch=prices.bars_for_code):
    targets = []
    for r in records:
        ld = r.get("listing_date")
        if not ld or ld > today.isoformat():
            continue
        ms = r.get("missing_since")
        if ms is not None and ms <= ld:
            continue  # 上場日より前に消えた=上場中止の可能性が高い
        targets.append(r)
    same_day = Counter(r["listing_date"] for r in targets)
    rows = []
    for r in sorted(targets, key=lambda x: (x["listing_date"], x["code"])):
        start = datetime.strptime(r["listing_date"], "%Y-%m-%d").date()
        end = min(start + timedelta(days=FETCH_DAYS), today)
        bars = fetch(r["code"] + "0", start, end)
        m = ipo_notify.metrics(r, cfg)
        row = {
            "code": r["code"], "company": r.get("company"), "market": r.get("market"),
            "listing_date": r["listing_date"], "offer_price": r.get("offer_price"),
            "absorb_oku": round(m["absorb"] / 1e8, 2) if m["absorb"] is not None else None,
            "mcap_oku": round(m["mcap"] / 1e8, 2) if m["mcap"] is not None else None,
            "sell_ratio": round(m["sell_ratio"], 4) if m["sell_ratio"] is not None else None,
            "tier": m["tier"], "upper_decided": m["upper"], "same_day_count": same_day[r["listing_date"]],
            "lead_manager": r.get("lead_manager"),
        }
        row.update(compute_outcome(r, bars))
        rows.append(row)
    return rows


def _fmt(x):
    return "-" if x is None else "{:+.2%}".format(x)


def summarize(rows):
    groups = [(u"全体", rows)]
    for tier in (u"軽量", u"中型", u"大型"):
        groups.append((tier, [r for r in rows if r["tier"] == tier]))
    lines = [u"{:<6} {:>4}  {:>10} {:>10}  {:>10} {:>10} {:>8}".format(
        u"区分", "N", u"初値騰落平均", u"中央値", u"d5平均", u"d5中央値", u"d5勝率")]
    for name, rs in groups:
        fr = [r["first_return"] for r in rs if r["first_return"] is not None]
        d5 = [r["d5_close_ret"] for r in rs if r["d5_close_ret"] is not None]
        win = (u"{:.1%}".format(sum(1 for x in d5 if x > 0) / float(len(d5)))) if d5 else "-"
        line = u"{:<6} {:>4}  {:>10} {:>10}  {:>10} {:>10} {:>8}".format(
            name, len(rs),
            _fmt(statistics.mean(fr) if fr else None), _fmt(statistics.median(fr) if fr else None),
            _fmt(statistics.mean(d5) if d5 else None), _fmt(statistics.median(d5) if d5 else None), win)
        if len(rs) < MIN_N_RELIABLE:
            line += u"  (N<30: 参考値)"
        lines.append(line)
    return u"\n".join(lines)


def write_csv(rows, path=OUT_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow(dict((k, "" if r.get(k) is None else r.get(k)) for k in COLUMNS))


def main():
    prices.load_dotenv()
    cfg = load_config()
    today = datetime.now(JST).date()
    rows = build_rows(ipo_store.load_listings(), cfg, today)
    write_csv(rows)
    print(summarize(rows))
    carried = [r["code"] for r in rows if (r["days_to_first"] or 0) >= 1]
    if carried:
        print(u"初値持ち越し: {}".format(", ".join(carried)))
    no_first = [r["code"] for r in rows if r["days_to_first"] is None]
    if no_first:
        print(u"初値が見つからない: {}".format(", ".join(no_first)))
    print(u"出力: {}({}件)".format(OUT_PATH, len(rows)))


if __name__ == "__main__":
    main()
