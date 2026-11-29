# -*- coding: utf-8 -*-
"""§9.6 の固定ケース。株価はモックする(J-Quantsは呼ばない)。"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from backtest import ir_backtest, prices

# 2026-10/11 の営業日(土日のみ休み。テスト期間に祝日は無い)
TRADING = set()
d = date(2026, 10, 1)
while d <= date(2026, 11, 30):
    if d.weekday() < 5:
        TRADING.add(d)
    d = date.fromordinal(d.toordinal() + 1)

BARS = {
    date(2026, 10, 15): {"50180": {"AdjO": 2400, "AdjC": 2483}, "92150": {"AdjO": 1000, "AdjC": 1000},
                         "13060": {"AdjO": 420.0, "AdjC": 421.0}},
    date(2026, 10, 16): {"50180": {"AdjO": 2983, "AdjC": 2983}, "92150": {"AdjO": 1000, "AdjC": 969},
                         "13060": {"AdjO": 425.6, "AdjC": 425.6}},
    date(2026, 10, 22): {"50180": {"AdjO": 2900, "AdjC": 2911}, "92150": {"AdjO": 980, "AdjC": 980},
                         "13060": {"AdjO": 425.6, "AdjC": 425.6}},
}


@pytest.fixture(autouse=True)
def mock_prices(monkeypatch):
    def bars_on(day):
        if day not in TRADING:
            return {}
        rows = dict(BARS.get(day, {}))
        rows.setdefault("99990", {"AdjO": 1, "AdjC": 1})  # 営業日であることを示すダミー
        return rows
    monkeypatch.setattr(prices, "bars_on", bars_on)


def _rec(code, pub, judgement="positive", strength=2, id_="tdnet:1", category="earnings_revision"):
    return {"id": id_, "code": code, "company": "X", "title": "T", "published_at": pub,
            "judgement": judgement, "strength": strength, "strength_source": "rule",
            "category": category, "model": "claude-haiku-5-5", "status": "judged"}


def test_5018_引け後の上方修正():
    t = ir_backtest.build_trades([_rec("5018", "2026-10-15T16:00:00+09:00", strength=3)], 2)[0]
    assert t["timing"] == "after_close"
    assert t["base_date"] == date(2026, 10, 15) and t["reaction_date"] == date(2026, 10, 16)
    assert t["r5_date"] == date(2026, 10, 22)
    assert round(t["gap"] * 100, 2) == 20.14
    assert round(t["excess_gap"] * 100, 2) == 19.04
    assert round(t["oc"] * 100, 2) == 0.00
    assert round(t["hold5"] * 100, 2) == -2.41


def test_9215_ギャップ0は勝ちに数えない():
    trades = ir_backtest.build_trades([_rec("9215", "2026-10-15T17:00:00+09:00")], 2)
    t = trades[0]
    assert round(t["gap"] * 100, 2) == 0.00
    assert round(t["excess_gap"] * 100, 2) == -1.09
    assert round(t["oc"] * 100, 2) == -3.10
    assert round(t["hold5"] * 100, 2) == -2.00
    assert ir_backtest.stats(trades)["win_rate"] == 0.0


def test_金曜夜のIRは月曜が反応日():
    timing, base, R = ir_backtest.classify("2026-11-13T18:00:00+09:00")
    assert (timing, base, R) == ("after_close", date(2026, 11, 13), date(2026, 11, 16))


def test_ざら場IR():
    timing, base, R = ir_backtest.classify("2026-10-15T13:00:00+09:00")
    assert (timing, base, R) == ("intraday", date(2026, 10, 14), date(2026, 10, 15))


def test_寄り前IRは前営業日が基準日():
    assert ir_backtest.classify("2026-10-16T08:00:00+09:00") == ("after_close", date(2026, 10, 15), date(2026, 10, 16))


def test_同じ銘柄と反応日はまとめて上位グループと最大強度():
    recs = [_rec("5018", "2026-10-15T16:00:00+09:00", judgement="neutral", strength=1, id_="tdnet:a"),
            _rec("5018", "2026-10-15T16:00:00+09:00", strength=3, id_="tdnet:b", category="dividend")]
    trades = ir_backtest.build_trades(recs, 2)
    assert len(trades) == 1
    assert trades[0]["group"] == ir_backtest.GROUP_NOTIFY
    assert trades[0]["strength"] == 3 and trades[0]["category"] == "dividend"
    assert trades[0]["ids"] == "tdnet:a | tdnet:b"


def test_株価が無い取引はprice_missing():
    trades = ir_backtest.build_trades([_rec("1111", "2026-10-15T16:00:00+09:00")], 2)
    s = ir_backtest.stats(trades)
    assert s["n"] == 0 and s["missing"] == 1


def test_合格判定():
    assert ir_backtest.verdict({"n": 120, "mean_gap": 0.012, "win_rate": 0.56}) == "合格"
    assert ir_backtest.verdict({"n": 50, "mean_gap": 0.012, "win_rate": 0.56}) == "データ不足"
    assert ir_backtest.verdict({"n": 120, "mean_gap": 0.009, "win_rate": 0.60}) == "不合格"
