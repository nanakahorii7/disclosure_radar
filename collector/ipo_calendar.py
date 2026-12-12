# -*- coding: utf-8 -*-
"""東証の営業日判定(設計書: docs/設計書_IPO通知.md §5.1)。"""
from datetime import timedelta

import jpholiday

# 東証の年末年始休業(祝日ではない日を含む)
_YEAR_END_HOLIDAYS = ((12, 31), (1, 1), (1, 2), (1, 3))
_MAX_SEARCH_DAYS = 30


def is_business_day(d):
    if d.weekday() >= 5:
        return False
    if jpholiday.is_holiday(d):
        return False
    if (d.month, d.day) in _YEAR_END_HOLIDAYS:
        return False
    return True


def next_business_day(d):
    """d より後で最初の営業日(d 自身は含まない)。"""
    x = d
    for _ in range(_MAX_SEARCH_DAYS):
        x += timedelta(days=1)
        if is_business_day(x):
            return x
    raise ValueError("{} の後{}日以内に営業日が無い".format(d, _MAX_SEARCH_DAYS))


def prev_business_day(d):
    """d より前で最も近い営業日(d 自身は含まない)。"""
    x = d
    for _ in range(_MAX_SEARCH_DAYS):
        x -= timedelta(days=1)
        if is_business_day(x):
            return x
    raise ValueError("{} の前{}日以内に営業日が無い".format(d, _MAX_SEARCH_DAYS))
