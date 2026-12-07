# -*- coding: utf-8 -*-
"""好材料IR通知のエントリポイント(設計書 docs/設計書_好材料IR通知.md §5.1 / §5.7)。

使い方:
    python -m collector.ir_run                      # 通常実行(直近 lookback_days 日分の未判定IR)
    python -m collector.ir_run --no-notify --max 5  # 通知せず5件だけ判定
    python -m collector.ir_run --backfill 2026-10-17:2026-11-16        # 件数と概算費用の表示だけ
    python -m collector.ir_run --backfill 2026-10-17:2026-11-16 --yes  # 判定する(通知はしない)
"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta

from collector import ir_filter, ir_judge, normalize, notify
from collector.run import load_dotenv
from collector.sources import tdnet
from collector.sources.edinet import JST

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IR_DIR = os.path.join(_ROOT, "data", "ir_judgments")
TEXT_CACHE_DIR = os.path.join(_ROOT, "cache", "ir_texts")

MAX_PDF_TRANSIENT = 5      # PDFの一時エラーがこの件数に達したら判定を打ち切る
BACKFILL_SAVE_EVERY = 100  # バックフィルで途中保存する間隔
# 概算費用の見積もり用(1件あたりの平均トークン数。設計書 §4.4)
EST_INPUT_TOKENS = 2700
EST_OUTPUT_TOKENS = 400


def _date_range(start, end):
    days = []
    d = start
    while d <= end:
        days.append(d)
        d += timedelta(days=1)
    return days


def fetch_docs(days):
    """各日のTDnet一覧をつないで返す。全日失敗なら None。"""
    docs = []
    ok = 0
    for i, day in enumerate(days):
        if i > 0:
            time.sleep(1)
        try:
            docs.extend(tdnet.fetch_day(day))
            ok += 1
        except Exception as e:
            print("[warn] TDnet一覧取得失敗 {}: {}".format(day.isoformat(), e))
    if ok == 0:
        return None
    return docs


def estimate_cost(model, input_tokens, output_tokens, config):
    price = (config.get("price_per_mtok") or {}).get(model)
    if not price:
        return None
    return input_tokens / 1e6 * price[0] + output_tokens / 1e6 * price[1]


def notify_target(rec, config):
    return (rec["status"] == "judged" and rec["judgement"] == "positive"
            and (rec["strength"] or 0) >= config["notify_min_strength"])


def assign_notify_skip_reason(rec, config):
    """通知対象でないレコードの notify_skip_reason を返す。通知対象なら None。"""
    if rec["status"] != "judged":
        return "skipped"
    if rec["judgement"] != "positive":
        return "not_positive"
    if (rec["strength"] or 0) < config["notify_min_strength"]:
        return "below_strength"
    return None


def judge_all(candidates, config, text_cache_dir=None):
    """候補を順に判定する。(records, aborted, fatal) を返す。"""
    records = []
    transient = 0
    aborted = False
    fatal = False
    interval = config.get("pdf_interval_sec", 1)
    for i, cand in enumerate(candidates):
        if i > 0:
            time.sleep(interval)
        try:
            rec = ir_judge.judge(cand, config, text_cache_dir=text_cache_dir)
        except ir_judge.TransientError as e:
            print("[warn] PDF取得失敗 {}: {}".format(cand["id"], e))
            transient += 1
            if transient >= MAX_PDF_TRANSIENT:
                print("[warn] PDFの一時エラーが{}件に達したため判定を打ち切り".format(transient))
                aborted = True
                break
            continue
        except ir_judge.ApiUnavailable as e:
            print("[{}] {}".format("error" if e.fatal else "warn", e))
            aborted = True
            fatal = e.fatal
            break
        records.append(rec)
    return records, aborted, fatal


def summarize(records, config):
    n = len(records)
    pos = sum(1 for r in records if r["status"] == "judged" and r["judgement"] == "positive")
    sent = sum(1 for r in records if r["notified"])
    skipped = sum(1 for r in records if r["status"] == "skipped")
    tok_in = sum(r.get("input_tokens") or 0 for r in records)
    tok_out = sum(r.get("output_tokens") or 0 for r in records)
    cost = 0.0
    unknown = False
    for r in records:
        if not r.get("model"):
            continue
        c = estimate_cost(r["model"], r.get("input_tokens") or 0, r.get("output_tokens") or 0, config)
        if c is None:
            unknown = True
        else:
            cost += c
    cost_text = "概算$?" if unknown else "概算${:.2f}".format(cost)
    reasons = {}
    for r in records:
        if r["status"] == "skipped":
            reasons[r["skip_reason"]] = reasons.get(r["skip_reason"], 0) + 1
    print("判定 {}件(好材料{} / 通知{} / skipped {}) 入力{}tok 出力{}tok {}".format(
        n, pos, sent, skipped, tok_in, tok_out, cost_text))
    if reasons:
        print("skip内訳: " + ", ".join("{} {}".format(k, v) for k, v in sorted(reasons.items())))


def run_backfill(args, config):
    try:
        start_s, end_s = args.backfill.split(":")
        start = datetime.strptime(start_s, "%Y-%m-%d").date()
        end = datetime.strptime(end_s, "%Y-%m-%d").date()
    except ValueError:
        print("[error] --backfill は YYYY-MM-DD:YYYY-MM-DD で指定する")
        return 1
    docs = fetch_docs(_date_range(start, end))
    if docs is None:
        print("[error] TDnet一覧を1日分も取得できなかった")
        return 1
    now = datetime.now(JST)
    cands = ir_filter.select_candidates(docs, config, now, ignore_age=True)
    cands = normalize.filter_new_items(cands, IR_DIR)
    if args.max:
        cands = cands[:args.max]
    model = config["model"]
    est = estimate_cost(model, EST_INPUT_TOKENS * len(cands), EST_OUTPUT_TOKENS * len(cands), config)
    print("候補 {}件、モデル {}、概算 {}".format(
        len(cands), model, "$?" if est is None else "${:.2f}".format(est)))
    if not args.yes:
        print("--yes を付けると判定を実行する(通知はしない)")
        return 0
    if not cands:
        return 0
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("[error] ANTHROPIC_API_KEY 未設定")
        return 1

    # 100件ごとに保存する(途中で止まっても費用をかけた判定が無駄にならないように)
    all_records = []
    for i in range(0, len(cands), BACKFILL_SAVE_EVERY):
        chunk = cands[i:i + BACKFILL_SAVE_EVERY]
        records, aborted, fatal = judge_all(chunk, config, text_cache_dir=TEXT_CACHE_DIR)
        for r in records:
            r["notified"] = False
            r["notify_skip_reason"] = "backfill"
        normalize.append_items(records, IR_DIR)
        all_records.extend(records)
        print("進捗: {}/{}件".format(min(i + BACKFILL_SAVE_EVERY, len(cands)), len(cands)))
        if aborted:
            summarize(all_records, config)
            return 1
    summarize(all_records, config)
    return 0


def run_normal(args, config):
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("[error] ANTHROPIC_API_KEY 未設定")
        return 1
    webhook = os.environ.get("DISCORD_WEBHOOK_URL_IR")
    if not args.no_notify and not webhook:
        print("[error] DISCORD_WEBHOOK_URL_IR 未設定")
        return 1

    now = datetime.now(JST)
    today = now.date()
    days = [today - timedelta(days=n) for n in range(config["lookback_days"], -1, -1)]
    docs = fetch_docs(days)
    if docs is None:
        print("[error] TDnet一覧を1日分も取得できなかった")
        return 1

    cands = ir_filter.select_candidates(docs, config, now)
    cands = normalize.filter_new_items(cands, IR_DIR)  # published_at 昇順で返る
    limit = args.max or config["max_judgments_per_run"]
    print("新しい候補 {}件(今回の判定 {}件)".format(len(cands), min(len(cands), limit)))
    cands = cands[:limit]
    if not cands:
        return 0

    # ローカル実行のときだけ本文を保存する(Actionsでは保存しない)
    cache_dir = None if os.environ.get("GITHUB_ACTIONS") else TEXT_CACHE_DIR
    records, aborted, fatal = judge_all(cands, config, text_cache_dir=cache_dir)

    exit_code = 0
    targets = []
    for r in records:
        reason = assign_notify_skip_reason(r, config)
        r["notified"] = False
        r["notify_skip_reason"] = reason
        if reason is None:
            if args.no_notify:
                r["notify_skip_reason"] = "dry_run"
            else:
                targets.append(r)

    if targets:
        max_alerts = config["max_alerts_per_run"]
        try:
            sent_ids = notify.send_ir_alerts(targets, webhook, max_alerts=max_alerts)
            failed = False
        except notify.IrSendError as e:
            print("[error] {}".format(e))
            sent_ids = e.sent_ids
            failed = True
            exit_code = 1
        sent = set(sent_ids)
        ordered = sorted(targets, key=lambda r: r.get("published_at") or "")
        ordered = sorted(ordered, key=lambda r: -(r.get("strength") or 0))
        in_limit = set(r["id"] for r in ordered[:max_alerts])
        for r in targets:
            if r["id"] in sent:
                r["notified"] = True
            elif r["id"] not in in_limit:
                r["notify_skip_reason"] = "overflow"
            elif failed:
                r["notify_skip_reason"] = "send_failed"

    normalize.append_items(records, IR_DIR)
    summarize(records, config)

    if fatal:
        exit_code = 1
    elif aborted and not records:
        exit_code = 1
    return exit_code


def main():
    parser = argparse.ArgumentParser(description="好材料IRの判定とDiscord通知")
    parser.add_argument("--no-notify", action="store_true", help="Discord通知を行わない")
    parser.add_argument("--max", type=int, default=None, help="判定する最大件数")
    parser.add_argument("--backfill", default=None, help="FROM:TO(YYYY-MM-DD:YYYY-MM-DD)。通知はしない")
    parser.add_argument("--yes", action="store_true", help="バックフィルで実際に判定する")
    args = parser.parse_args()

    load_dotenv()
    config = ir_filter.load_config()
    if args.backfill:
        code = run_backfill(args, config)
    else:
        code = run_normal(args, config)
    sys.exit(code)


if __name__ == "__main__":
    main()
