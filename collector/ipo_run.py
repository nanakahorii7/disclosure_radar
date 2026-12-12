# -*- coding: utf-8 -*-
"""IPO上場予定の収集と通知(設計書: docs/設計書_IPO通知.md)。

使い方:
    python -m collector.ipo_run                          # 通常実行(時間窓内なら通知)
    python -m collector.ipo_run --no-notify              # 送らずに payload を標準出力へ
    python -m collector.ipo_run --now 2026-12-21T18:00   # 現在時刻(JST)を指定して判定
    python -m collector.ipo_run --test-send 2026-12-22   # その上場日の通知を【テスト】付きで送る(マーカーなし)

本命の起動は cron-job.org からの workflow_dispatch。Actions の schedule は大幅に遅れるので保険で、
遅れて起動した回は時間窓の外になり通知しない(データ蓄積だけ行う)。
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

import yaml

from collector import ipo_notify, ipo_store
from collector.ipo_calendar import is_business_day, next_business_day
from collector.run import load_dotenv
from collector.sources import jpx_ipo
from collector.sources.edinet import JST

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(_ROOT, "config", "ipo.yml")


def load_config(path=CONFIG_PATH):
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    return config.get("ipo") or {}


def targets(records, day):
    """上場日 day の通知対象(JPXページから消えたものは除く)。"""
    iso = day.isoformat()
    return [r for r in records if r.get("listing_date") == iso and r.get("missing_since") is None]


def due_notifications(now, records, marks, cfg):
    """今送るべき [(kind, 上場日)] を返す。kind は "preview" / "morning"。"""
    today = now.date()
    t = now.strftime("%H:%M")
    due = []
    if not is_business_day(today):
        return due
    pw = cfg.get("preview_window", ["12:00", "23:59"])
    mw = cfg.get("morning_window", ["06:00", "10:59"])
    if pw[0] <= t <= pw[1]:
        day = next_business_day(today)
        if targets(records, day) and "preview" not in marks.get(day.isoformat(), {}):
            due.append(("preview", day))
    if mw[0] <= t <= mw[1]:
        day = today
        if targets(records, day) and "morning" not in marks.get(day.isoformat(), {}):
            due.append(("morning", day))
    return due


def fetch_outlines(records, cfg, log=print):
    """会社概要PDFが未取得の銘柄を取得・解析して records を更新する。取得を試みた件数を返す。"""
    pending = [r for r in records if r.get("outline_status") == "pending" and r.get("outline_url")]
    pending.sort(key=lambda r: (r.get("listing_date") is None, r.get("listing_date") or "", r["code"]))
    pending = pending[:cfg.get("outline_max_per_run", 60)]
    max_attempts = cfg.get("outline_max_attempts", 3)
    interval = cfg.get("outline_interval_sec", 1)
    for i, rec in enumerate(pending):
        if i > 0:
            time.sleep(interval)
        rec["outline_attempts"] = (rec.get("outline_attempts") or 0) + 1
        error = None
        try:
            parsed = jpx_ipo.parse_outline_text(jpx_ipo.fetch_outline_text(rec["outline_url"]))
            for k, v in parsed.items():
                if v is not None:
                    rec[k] = v
            if parsed["listed_shares"] is None:
                error = "上場時発行済株式総数が見つからない"
        except Exception as e:  # PDFの失敗はその銘柄だけにとどめる
            error = repr(e)
        if error is None:
            rec["outline_status"] = "ok"
            continue
        if rec["outline_attempts"] >= max_attempts:
            rec["outline_status"] = "error"
        log("[ipo] 会社概要PDF取得失敗 {} ({}/{}): {}".format(
            rec["code"], rec["outline_attempts"], max_attempts, error))
    return len(pending)


def build_payloads(kind, day, records, now, cfg, test=False):
    recs = targets(records, day)
    if kind == "preview":
        return ipo_notify.build_preview_payloads(day, recs, now.date(), cfg, test=test)
    return ipo_notify.build_morning_payloads(day, recs, cfg, test=test)


def _parse_now(text):
    if not text:
        return datetime.now(JST)
    return datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=JST)


def main():
    parser = argparse.ArgumentParser(description="IPO上場予定の収集と通知")
    parser.add_argument("--no-notify", action="store_true", help="送らずに payload を標準出力に出す")
    parser.add_argument("--now", default=None, help="現在時刻(JST) YYYY-MM-DDTHH:MM。既定は実時刻")
    parser.add_argument("--test-send", default=None, metavar="YYYY-MM-DD",
                        help="その上場日の前日通知・当日朝通知を【テスト】付きで送る(マーカーは書かない)")
    args = parser.parse_args()

    load_dotenv()
    cfg = load_config()
    now = _parse_now(args.now)
    now_iso = now.isoformat(timespec="seconds")

    html = jpx_ipo.fetch_new_listings_html(cfg.get("source_url"))
    parsed = jpx_ipo.parse_new_listings(html)

    records, stats = ipo_store.upsert(ipo_store.load_listings(), parsed, now_iso)
    fetched = fetch_outlines(records, cfg)
    ipo_store.save_listings(records)

    summary = "[ipo] 解析 {}件(新規 {} / 更新 {} / 消失 {}) PDF取得 {}件".format(
        len(parsed), stats["new"], stats["updated"], stats["missing"], fetched)

    webhook = os.environ.get("DISCORD_WEBHOOK_URL_IPO")

    if args.test_send:
        day = datetime.strptime(args.test_send, "%Y-%m-%d").date()
        if not targets(records, day):
            print(summary)
            print("[ipo] {} 上場の銘柄が無いのでテスト送信できない".format(day.isoformat()))
            sys.exit(1)
        if not webhook:
            print(summary)
            print("[ipo] DISCORD_WEBHOOK_URL_IPO 未設定のためテスト送信できない")
            sys.exit(1)
        payloads = (build_payloads("preview", day, records, now, cfg, test=True)
                    + build_payloads("morning", day, records, now, cfg, test=True))
        ipo_notify.send_payloads(payloads, webhook)
        print(summary + " テスト送信 {}".format(day.isoformat()))
        return

    marks = ipo_store.load_marks()
    due = due_notifications(now, records, marks, cfg)
    if not due:
        print(summary + " 通知なし")
        print("[ipo] 通知対象なし(時間窓外または送信済み)")
        return

    if args.no_notify:
        for kind, day in due:
            print("[ipo] --no-notify: {} {} の payload".format(kind, day.isoformat()))
            for payload in build_payloads(kind, day, records, now, cfg):
                print(json.dumps(payload, ensure_ascii=False, indent=2))
        print(summary + " 通知スキップ(--no-notify) " + " ".join(
            "{}:{}".format(k, d.isoformat()) for k, d in due))
        return

    if not webhook:
        print(summary)
        print("[ipo] DISCORD_WEBHOOK_URL_IPO 未設定のため通知スキップ")
        return

    sent = []
    for kind, day in due:
        try:
            ipo_notify.send_payloads(build_payloads(kind, day, records, now, cfg), webhook)
        except RuntimeError as e:
            print(summary)
            print("[ipo] {} {} {}".format(e, kind, day.isoformat()))
            sys.exit(1)
        # 送信に成功してからマーカーを書く(失敗した通知を永久に落とさないため)
        marks.setdefault(day.isoformat(), {})[kind] = now_iso
        ipo_store.save_marks(marks)
        sent.append("{}:{}".format(kind, day.isoformat()))
    print(summary + " 通知 " + " ".join(sent))


if __name__ == "__main__":
    main()
