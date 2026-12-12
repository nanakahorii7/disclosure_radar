# -*- coding: utf-8 -*-
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector.ipo_calendar import is_business_day, next_business_day, prev_business_day


def test_next_business_day_over_weekend():
    assert next_business_day(date(2026, 12, 25)) == date(2026, 12, 28)


def test_next_business_day_over_year_end():
    assert next_business_day(date(2026, 12, 30)) == date(2027, 1, 4)


def test_next_business_day_over_holiday():
    assert next_business_day(date(2027, 1, 8)) == date(2027, 1, 12)  # 1/11 成人の日


def test_prev_business_day():
    assert prev_business_day(date(2026, 12, 22)) == date(2026, 12, 21)
    assert prev_business_day(date(2026, 12, 14)) == date(2026, 12, 11)


def test_is_business_day():
    assert is_business_day(date(2026, 12, 21))
    assert not is_business_day(date(2026, 12, 19))   # 土
    assert not is_business_day(date(2026, 12, 31))   # 大納会後の休業
    assert not is_business_day(date(2027, 1, 2))
    assert not is_business_day(date(2027, 1, 11))    # 祝日
