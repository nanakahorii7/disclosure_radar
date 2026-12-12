# -*- coding: utf-8 -*-
import os
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector import ipo_run
from collector.sources.edinet import JST

CFG = ipo_run.load_config()


def _rec(code, listing_date, missing_since=None):
    return {"code": code, "listing_date": listing_date, "missing_since": missing_since}


RECORDS = [
    _rec("711A", "2026-12-22"),
    _rec("686A", "2026-12-18"), _rec("688A", "2026-12-18"), _rec("710A", "2026-12-18"),
    _rec("999A", "2026-12-14"),
]


def _now(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=JST)


def test_preview_in_window():
    assert ipo_run.due_notifications(_now(2026, 12, 21, 18, 0), RECORDS, {}, CFG) == [("preview", date(2026, 12, 22))]


def test_morning_in_window():
    assert ipo_run.due_notifications(_now(2026, 12, 22, 7, 30), RECORDS, {}, CFG) == [("morning", date(2026, 12, 22))]


def test_window_edges():
    assert ipo_run.due_notifications(_now(2026, 12, 21, 11, 59), RECORDS, {}, CFG) == []
    assert ipo_run.due_notifications(_now(2026, 12, 21, 23, 59), RECORDS, {}, CFG) == [("preview", date(2026, 12, 22))]
    assert ipo_run.due_notifications(_now(2026, 12, 22, 5, 59), RECORDS, {}, CFG) == []
    assert ipo_run.due_notifications(_now(2026, 12, 22, 10, 59), RECORDS, {}, CFG) == [("morning", date(2026, 12, 22))]
    assert ipo_run.due_notifications(_now(2026, 12, 22, 11, 0), RECORDS, {}, CFG) == []


def test_late_schedule_run_after_midnight_sends_nothing():
    # 前日18時の schedule が深夜2時に遅れて起動しても「明日上場」は送らない
    assert ipo_run.due_notifications(_now(2026, 12, 22, 2, 0), RECORDS, {}, CFG) == []


def test_friday_preview_for_monday():
    assert ipo_run.due_notifications(_now(2026, 12, 11, 18, 0), RECORDS, {}, CFG) == [("preview", date(2026, 12, 14))]


def test_weekend_sends_nothing():
    assert ipo_run.due_notifications(_now(2026, 12, 19, 18, 0), RECORDS, {}, CFG) == []
    assert ipo_run.due_notifications(_now(2026, 12, 13, 7, 30), RECORDS, {}, CFG) == []


def test_already_sent():
    marks = {"2026-12-22": {"preview": "2026-12-21T18:00:31+09:00"}}
    assert ipo_run.due_notifications(_now(2026, 12, 21, 21, 0), RECORDS, marks, CFG) == []
    assert ipo_run.due_notifications(_now(2026, 12, 22, 7, 30), RECORDS, marks, CFG) == [("morning", date(2026, 12, 22))]


def test_no_listing_no_notification():
    assert ipo_run.due_notifications(_now(2026, 12, 22, 18, 0), RECORDS, {}, CFG) == []  # 12/23 上場なし


def test_missing_records_are_not_targets():
    recs = [_rec("711A", "2026-12-22", missing_since="2026-12-20T18:00:00+09:00")]
    assert ipo_run.due_notifications(_now(2026, 12, 21, 18, 0), recs, {}, CFG) == []


def test_fetch_outlines_marks_error_after_max_attempts(monkeypatch):
    def boom(url, timeout=30):
        raise IOError("404")
    monkeypatch.setattr(ipo_run.jpx_ipo, "fetch_outline_text", boom)
    rec = {"code": "711A", "listing_date": "2026-12-22", "outline_url": "https://example.invalid/x.pdf",
           "outline_status": "pending", "outline_attempts": 2}
    logs = []
    n = ipo_run.fetch_outlines([rec], dict(CFG, outline_interval_sec=0), log=logs.append)
    assert n == 1
    assert rec["outline_status"] == "error" and rec["outline_attempts"] == 3
    assert "711A" in logs[0]


def test_fetch_outlines_ok(monkeypatch):
    text = u"上場時発行済株式総数 6,300,000株\n業種別分類・コード 卸売業・711A\n幹事取引参加者 野村證券㈱\n"
    monkeypatch.setattr(ipo_run.jpx_ipo, "fetch_outline_text", lambda url, timeout=30: text)
    rec = {"code": "711A", "listing_date": "2026-12-22", "outline_url": "https://example.invalid/x.pdf",
           "outline_status": "pending", "outline_attempts": 0}
    ipo_run.fetch_outlines([rec], CFG)
    assert rec["outline_status"] == "ok"
    assert rec["listed_shares"] == 6300000 and rec["industry"] == u"卸売業"
