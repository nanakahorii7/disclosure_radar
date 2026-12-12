# -*- coding: utf-8 -*-
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest import ipo_outcomes
from collector import ipo_run

CFG = ipo_run.load_config()


def _bar(d, o, c, vo=1000.0, ul="0"):
    return {"Date": d, "O": o, "C": c, "AdjO": o, "AdjC": c, "Vo": vo, "UL": ul}


def test_674A_listing_day_first_price():
    # 実測: 674A Beyont 2026-12-11 上場、公開価格2,050円、O=2057 C=2557 UL=1
    rec = {"code": "674A", "listing_date": "2026-12-11", "offer_price": 2050}
    out = ipo_outcomes.compute_outcome(rec, [_bar("2026-12-11", 2057.0, 2557.0, ul="1")])
    assert out["days_to_first"] == 0
    assert round(out["first_return"], 4) == 0.0034
    assert round(out["d0_close_ret"], 4) == 0.2431
    assert out["first_day_upper_limit"] is True
    assert out["d1_close_ret"] is None


def test_carried_over_first_price():
    # 実測: 554A は上場日の行が O/Vo とも null で、翌営業日に初値
    rec = {"code": "554A", "listing_date": "2026-04-21", "offer_price": 660}
    bars = [{"Date": "2026-04-21", "O": None, "C": None, "AdjO": None, "AdjC": None, "Vo": None, "UL": "0"},
            _bar("2026-04-22", 1674.0, 1930.0), _bar("2026-04-23", 1650.0, 2102.0, ul="1")]
    out = ipo_outcomes.compute_outcome(rec, bars)
    assert out["days_to_first"] == 1
    assert out["first_date"] == "2026-04-22"
    assert round(out["d1_close_ret"], 4) == round(2102.0 / 1674.0 - 1, 4)


def test_direct_listing_uses_reference_price():
    rec = {"code": "646A", "listing_date": "2026-09-29", "offer_price": None, "reference_price": 200}
    out = ipo_outcomes.compute_outcome(rec, [_bar("2026-09-29", 218.0, 240.0)])
    assert out["basis"] == "reference"
    assert round(out["first_return"], 2) == 0.09


def test_build_rows_skips_future_and_cancelled():
    recs = [
        {"code": "674A", "listing_date": "2026-12-11", "offer_price": 2050, "missing_since": None,
         "public_shares": 0, "secondary_shares": 0, "oa_shares": 0},
        {"code": "711A", "listing_date": "2026-12-22", "offer_price": 1250, "missing_since": None},
        {"code": "999A", "listing_date": "2026-12-10", "offer_price": 1000,
         "missing_since": "2026-12-05T18:00:00+09:00"},
    ]
    calls = []

    def fake_fetch(code5, start, end):
        calls.append((code5, start, end))
        return [_bar("2026-12-11", 2057.0, 2557.0)]

    rows = ipo_outcomes.build_rows(recs, CFG, date(2026, 12, 12), fetch=fake_fetch)
    assert [r["code"] for r in rows] == ["674A"]
    assert calls == [("674A0", date(2026, 12, 11), date(2026, 12, 12))]
