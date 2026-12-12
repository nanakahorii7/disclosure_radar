# -*- coding: utf-8 -*-
"""J-Quants v2 の日足(全銘柄・日付指定)取得とキャッシュ。バックテスト専用(Actionsでは使わない)。

認証は x-api-key ヘッダー(v1のトークン取得フローは使わない)。銘柄コードは5桁。
"""
import json
import os
import time
from datetime import datetime, timedelta

import requests

from collector.sources.edinet import JST

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BARS_DIR = os.path.join(_ROOT, "cache", "bars")
API_URL = "https://api.jquants.com/v2/equities/bars/daily"
MAX_SEARCH_DAYS = 20

_memo = {}


def load_dotenv():
    from collector.run import load_dotenv as _load
    _load()


def _fetch(day):
    key = os.environ.get("JQUANTS_API_KEY")
    if not key:
        raise RuntimeError("JQUANTS_API_KEY 未設定(.env に追加する)")
    rows = []
    params = {"date": day.strftime("%Y-%m-%d")}
    while True:
        for attempt in range(4):
            res = requests.get(API_URL, headers={"x-api-key": key}, params=params, timeout=30)
            if res.status_code != 429:
                break
            time.sleep(10)
        res.raise_for_status()
        body = res.json()
        rows.extend(body.get("data", []))
        pkey = body.get("pagination_key")
        if not pkey:
            return rows
        params["pagination_key"] = pkey


def bars_on(day):
    """{5桁コード: 行dict}。休場日は {}。キャッシュ(cache/bars/YYYY-MM-DD.json)を通す。"""
    if day in _memo:
        return _memo[day]
    path = os.path.join(BARS_DIR, day.strftime("%Y-%m-%d") + ".json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
    else:
        today = datetime.now(JST).date()
        if day > today:
            rows = []  # 未来の日はデータが無い(保存もしない)
        else:
            rows = _fetch(day)
            if day < today:  # 当日分は夕方まで空のことがあるので保存しない
                os.makedirs(BARS_DIR, exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(rows, f, ensure_ascii=False)
    result = {}
    for row in rows:
        code = row.get("Code")
        if code:
            result[code] = row
    _memo[day] = result
    return result


def is_trading_day(day):
    return bool(bars_on(day))


def next_trading_day(day, n=1):
    """day より後の n 番目の営業日。最大20日先まで探して無ければ None。"""
    d = day
    count = 0
    for _ in range(MAX_SEARCH_DAYS):
        d += timedelta(days=1)
        if is_trading_day(d):
            count += 1
            if count == n:
                return d
    return None


def prev_trading_day_or_same(day):
    """day 以前で最も近い営業日。"""
    d = day
    for _ in range(MAX_SEARCH_DAYS):
        if is_trading_day(d):
            return d
        d -= timedelta(days=1)
    return None


# ---- 銘柄コード指定の日足(IPO上場後騰落の後計算用。設計書_IPO通知.md §7.2) ----

BARS_CODE_DIR = os.path.join(_ROOT, "cache", "bars_code")


def _fetch_code(code5, start, end):
    key = os.environ.get("JQUANTS_API_KEY")
    if not key:
        raise RuntimeError("JQUANTS_API_KEY 未設定(.env に追加する)")
    rows = []
    params = {"code": code5, "from": start.strftime("%Y-%m-%d"), "to": end.strftime("%Y-%m-%d")}
    while True:
        for attempt in range(4):
            res = requests.get(API_URL, headers={"x-api-key": key}, params=params, timeout=30)
            if res.status_code != 429:
                break
            time.sleep(10)
        res.raise_for_status()
        body = res.json()
        rows.extend(body.get("data", []))
        pkey = body.get("pagination_key")
        if not pkey:
            return rows
        params["pagination_key"] = pkey


def bars_for_code(code5, start, end):
    """1銘柄の日足の行リスト(Date昇順)。end が今日より前ならキャッシュする。上場前の日付には行が無い。"""
    path = os.path.join(BARS_CODE_DIR, "{}_{}_{}.json".format(code5, start.isoformat(), end.isoformat()))
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
    else:
        rows = _fetch_code(code5, start, end)
        if end < datetime.now(JST).date():
            os.makedirs(BARS_CODE_DIR, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(rows, f, ensure_ascii=False)
    return sorted(rows, key=lambda r: r.get("Date") or "")
