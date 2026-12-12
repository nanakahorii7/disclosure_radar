# -*- coding: utf-8 -*-
"""IPO上場予定データ(data/ipo/listings.jsonl)と送信済みマーカー(data/ipo/notified.json)の読み書き。

設計書: docs/設計書_IPO通知.md §4.3・§5.6
"""
import json
import os
from collections import OrderedDict

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IPO_DIR = os.path.join(_ROOT, "data", "ipo")
LISTINGS_PATH = os.path.join(IPO_DIR, "listings.jsonl")
MARKS_PATH = os.path.join(IPO_DIR, "notified.json")

# JPXページ由来のフィールド(変わったら updated_at を更新する)
JPX_FIELDS = [
    "company", "market", "listing_date", "listing_date_raw", "approval_date", "direct_listing",
    "price_range_low", "price_range_high", "offer_price", "reference_price",
    "public_shares", "secondary_shares", "oa_shares", "unit", "outline_url",
]
OUTLINE_FIELDS = ["listed_shares", "industry", "business", "lead_manager"]

# 保存時のキー順(§4.3の表の順)
FIELD_ORDER = (["code"] + JPX_FIELDS +["outline_status", "outline_attempts"]
               + OUTLINE_FIELDS + ["first_seen_at", "updated_at", "missing_since"])


def load_listings(path=LISTINGS_PATH):
    if not os.path.exists(path):
        return []
    records = []
    with open(path, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError as e:
                # 黙って捨てると蓄積が消えるので止める
                raise ValueError("{} の{}行目が読めない: {}".format(path, lineno, e))
    return records


def _sort_key(rec):
    d = rec.get("listing_date")
    return (d is None, d or "", rec.get("code") or "")


def save_listings(records, path=LISTINGS_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for rec in sorted(records, key=_sort_key):
            ordered = OrderedDict((k, rec.get(k)) for k in FIELD_ORDER)
            f.write(json.dumps(ordered, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def upsert(records, parsed, now):
    """解析結果を既存レコードに反映する。(records, stats) を返す。

    now は ISO8601 (JST) 文字列。stats は {"new": n, "updated": n, "missing": n}。
    """
    by_code = OrderedDict((r["code"], dict(r)) for r in records)
    stats = {"new": 0, "updated": 0, "missing": 0}
    seen = set()
    for p in parsed:
        code = p["code"]
        seen.add(code)
        cur = by_code.get(code)
        if cur is None:
            rec = {"code": code}
            for k in JPX_FIELDS:
                rec[k] = p.get(k)
            rec["outline_status"] = "pending" if p.get("outline_url") else "none"
            rec["outline_attempts"] = 0
            for k in OUTLINE_FIELDS:
                rec[k] = None
            rec["first_seen_at"] = now
            rec["updated_at"] = now
            rec["missing_since"] = None
            by_code[code] = rec
            stats["new"] += 1
            continue
        changed = [k for k in JPX_FIELDS if cur.get(k) != p.get(k)]
        if changed:
            if "outline_url" in changed:
                cur["outline_status"] = "pending" if p.get("outline_url") else "none"
                cur["outline_attempts"] = 0
            for k in JPX_FIELDS:
                cur[k] = p.get(k)
            cur["updated_at"] = now
            stats["updated"] += 1
        cur["missing_since"] = None
    for code, rec in by_code.items():
        if code not in seen and rec.get("missing_since") is None:
            rec["missing_since"] = now
            stats["missing"] += 1
    return list(by_code.values()), stats


def load_marks(path=MARKS_PATH):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_marks(marks, path=MARKS_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(marks, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
