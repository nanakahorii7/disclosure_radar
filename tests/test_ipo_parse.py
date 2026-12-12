# -*- coding: utf-8 -*-
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector import ipo_store
from collector.sources import jpx_ipo

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
PAGE = os.path.join(FIXTURES, "jpx_new_20261212.html")
OUTLINE = os.path.join(FIXTURES, "jpx_outline_711A.txt")


@pytest.fixture(scope="module")
def parsed():
    with io.open(PAGE, encoding="utf-8") as f:
        return jpx_ipo.parse_new_listings(f.read())


def _by_code(records):
    return dict((r["code"], r) for r in records)


def test_count_excludes_technical_listings(parsed):
    assert len(parsed) == 49
    codes = set(r["code"] for r in parsed)
    for tech in ("640A", "641A", "642A", "590A", "575A", "543A", "544A", "545A", "546A", "547A"):
        assert tech not in codes


def test_711A_all_fields(parsed):
    r = _by_code(parsed)["711A"]
    assert r == {
        "code": "711A",
        "company": u"ユニテックフーズ（株）",
        "market": u"スタンダード",
        "listing_date": "2026-12-22",
        "listing_date_raw": "2026/12/22",
        "approval_date": "2026-11-18",
        "direct_listing": False,
        "price_range_low": 1180,
        "price_range_high": 1250,
        "offer_price": 1250,
        "reference_price": None,
        "public_shares": 300000,
        "secondary_shares": 1507900,
        "oa_shares": 271100,
        "unit": 100,
        "outline_url": "https://www.jpx.co.jp/listing/stocks/new/t13vrt000002pyr9-att/12UNITECFOODS-Outline.pdf",
    }


def test_company_name_without_interview_link(parsed):
    assert _by_code(parsed)["673A"]["company"] == u"ＮＯＴＡ（株）"


def test_direct_listing(parsed):
    r = _by_code(parsed)["646A"]
    assert r["direct_listing"] is True
    assert r["reference_price"] == 200
    assert r["offer_price"] is None
    assert r["price_range_low"] is None and r["price_range_high"] is None
    assert r["public_shares"] == 0 and r["secondary_shares"] == 0 and r["oa_shares"] == 0


def test_secondary_only(parsed):
    r = _by_code(parsed)["676A"]
    assert r["public_shares"] == 0
    assert r["secondary_shares"] == 8081500
    assert r["oa_shares"] == 1212200


def test_oa_only(parsed):
    r = _by_code(parsed)["542A"]
    assert r["secondary_shares"] == 0
    assert r["oa_shares"] == 246000


def test_rounding_of_kshares():
    assert jpx_ipo._kshares("4.35") == 4350
    assert jpx_ipo._kshares("-") == 0


def test_broken_page_raises():
    with pytest.raises(ValueError):
        jpx_ipo.parse_new_listings("<html><body><p>メンテナンス中</p></body></html>")


def test_outline_text():
    with io.open(OUTLINE, encoding="utf-8") as f:
        r = jpx_ipo.parse_outline_text(f.read())
    assert r["listed_shares"] == 6300000
    assert r["industry"] == u"卸売業"
    assert r["lead_manager"] == u"野村證券㈱"
    assert r["business"].startswith(u"素材販売")


def test_outline_industry_with_middle_dot_on_next_line():
    # 実測(500A ＴＯブックス): ラベルの次の行に値があり、業種名に「・」を含む
    text = u"事業の内容 ライトノベル及びコミックを中心とした企画\nグッズ展開を担う事業\n業種別分類・コード\n情報・通信業・500A（新証券コード（ISIN）JP3538560008）\n"
    r = jpx_ipo.parse_outline_text(text)
    assert r["industry"] == u"情報・通信業"
    assert r["business"] == u"ライトノベル及びコミックを中心とした企画グッズ展開を担う事業"


def test_outline_text_missing_fields():
    r = jpx_ipo.parse_outline_text(u"会社名 テスト株式会社\n")
    assert r == {"listed_shares": None, "industry": None, "business": None, "lead_manager": None}


# ---- upsert ----

NOW1 = "2026-12-14T18:00:21+09:00"
NOW2 = "2026-12-15T18:00:05+09:00"


def test_upsert_new_update_missing(parsed):
    recs, stats = ipo_store.upsert([], parsed, NOW1)
    assert stats == {"new": 49, "updated": 0, "missing": 0}
    r = _by_code(recs)["711A"]
    assert r["outline_status"] == "pending" and r["outline_attempts"] == 0
    assert r["first_seen_at"] == NOW1 and r["missing_since"] is None

    # 同じ内容なら更新なし
    recs2, stats2 = ipo_store.upsert(recs, parsed, NOW2)
    assert stats2 == {"new": 0, "updated": 0, "missing": 0}
    assert _by_code(recs2)["711A"]["updated_at"] == NOW1

    # 711Aの上場日が変わり、686Aが消えた
    changed = [dict(p) for p in parsed if p["code"] != "686A"]
    for p in changed:
        if p["code"] == "711A":
            p["listing_date"] = "2026-12-24"
    recs3, stats3 = ipo_store.upsert(recs2, changed, NOW2)
    assert stats3 == {"new": 0, "updated": 1, "missing": 1}
    m = _by_code(recs3)
    assert m["711A"]["listing_date"] == "2026-12-24" and m["711A"]["updated_at"] == NOW2
    assert m["686A"]["missing_since"] == NOW2

    # 再び現れたら missing_since を戻す
    recs4, _ = ipo_store.upsert(recs3, parsed, NOW2)
    assert _by_code(recs4)["686A"]["missing_since"] is None


def test_save_and_load_roundtrip(parsed, tmp_path):
    recs, _ = ipo_store.upsert([], parsed, NOW1)
    path = str(tmp_path / "listings.jsonl")
    ipo_store.save_listings(recs, path)
    loaded = ipo_store.load_listings(path)
    assert len(loaded) == 49
    assert loaded[0]["listing_date"] <= loaded[-1]["listing_date"]
    assert list(loaded[0].keys())[0] == "code"
