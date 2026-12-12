# -*- coding: utf-8 -*-
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector import ipo_notify, ipo_run

CFG = ipo_run.load_config()

REC_711A = {
    "code": "711A", "company": u"ユニテックフーズ（株）", "market": u"スタンダード",
    "listing_date": "2026-12-22", "direct_listing": False,
    "price_range_low": 1180, "price_range_high": 1250, "offer_price": 1250, "reference_price": None,
    "public_shares": 300000, "secondary_shares": 1507900, "oa_shares": 271100, "unit": 100,
    "outline_url": "https://www.jpx.co.jp/listing/stocks/new/t13vrt000002pyr9-att/12UNITECFOODS-Outline.pdf",
    "listed_shares": 6300000, "industry": u"卸売業", "lead_manager": u"野村證券㈱",
    "business": u"素材販売（食品原料、食品添加物）、素材加工製品（ブレンド及びその他加工）の製造販売、ODM（食品・化粧品）、商品開発コンサルティング（食品）",
    "missing_since": None,
}

REC_DIRECT = {
    "code": "646A", "company": u"クラサスケミカル（株）", "market": u"スタンダード",
    "listing_date": "2026-09-29", "direct_listing": True,
    "price_range_low": None, "price_range_high": None, "offer_price": None, "reference_price": 200,
    "public_shares": 0, "secondary_shares": 0, "oa_shares": 0, "unit": 100,
    "outline_url": None, "listed_shares": None, "industry": None, "lead_manager": None, "business": None,
    "missing_since": None,
}


def test_metrics_711A():
    m = ipo_notify.metrics(REC_711A, CFG)
    assert m["total"] == 2079000
    assert m["absorb"] == 2598750000
    assert m["mcap"] == 7875000000
    assert round(m["sell_ratio"], 4) == 0.8557
    assert m["upper"] is True and m["lower"] is False
    assert m["tier"] == u"中型"


def test_metrics_tiers():
    light = dict(REC_711A, offer_price=400)   # 400 × 2,079,000 = 8.3億
    large = dict(REC_711A, offer_price=2500)  # 52.0億
    assert ipo_notify.metrics(light, CFG)["tier"] == u"軽量"
    assert ipo_notify.metrics(large, CFG)["tier"] == u"大型"


def test_metrics_direct_listing():
    m = ipo_notify.metrics(REC_DIRECT, CFG)
    assert m["absorb"] is None and m["mcap"] is None and m["sell_ratio"] is None and m["tier"] is None


def test_preview_embed_711A():
    e = ipo_notify.to_preview_embed(REC_711A, CFG)
    assert e["title"] == u"\U0001F195 [711A] ユニテックフーズ（株） | スタンダード"
    assert e["url"] == "https://kabutan.jp/stock/?code=711A"
    assert e["color"] == 0xFB8C00
    lines = e["description"].split("\n")
    assert lines[0] == u"公開価格 **1,250円**(仮条件 1,180〜1,250円・**上限で決定**)"
    assert lines[1] == u"想定時価総額 **78.8億円** ・ 吸収金額 **26.0億円**(中型)"
    assert lines[2] == u"公募 300千株 / 売出 1,507.9千株 / OA 271.1千株(売出比率 85.6%)"
    assert lines[3] == u"業種 卸売業 ・ 主幹事 野村證券㈱"
    assert lines[4].startswith(u"事業 素材販売") and lines[4].endswith(u"…")
    assert len(lines[4]) == len(u"事業 ") + 60 + 1
    assert lines[5] == u"[会社概要PDF](" + REC_711A["outline_url"] + ")"


def test_preview_embed_lower_and_unknown_price():
    lower = dict(REC_711A, offer_price=1180)
    assert u"**下限で決定**" in ipo_notify.to_preview_embed(lower, CFG)["description"]
    unknown = dict(REC_711A, offer_price=None)
    d = ipo_notify.to_preview_embed(unknown, CFG)["description"].split("\n")
    assert d[0] == u"公開価格 未定(仮条件 1,180〜1,250円)"
    assert d[1] == u"想定時価総額 -"


def test_preview_embed_direct_listing():
    e = ipo_notify.to_preview_embed(REC_DIRECT, CFG)
    assert e["description"] == u"直接上場(公募・売出なし)・流通参考値段 200円\n想定時価総額 -"
    assert e["color"] == 0x757575


def test_preview_header_tomorrow_and_next_business_day():
    p = ipo_notify.build_preview_payloads(date(2026, 12, 22), [REC_711A], date(2026, 12, 21), CFG)
    assert p[0]["content"] == u"\U0001F4C5 **明日 12/22(火) 上場 1社**"
    p = ipo_notify.build_preview_payloads(date(2026, 12, 14), [REC_711A], date(2026, 12, 11), CFG)
    assert p[0]["content"] == u"\U0001F4C5 **次の営業日 12/14(月) 上場 1社**"
    p = ipo_notify.build_preview_payloads(date(2026, 12, 22), [REC_711A], date(2026, 12, 21), CFG, test=True)
    assert p[0]["content"].startswith(u"【テスト】")


def test_preview_splits_over_10_and_sorts_light_first():
    recs = [dict(REC_711A, code="{:03d}A".format(i), offer_price=1000 + i) for i in range(12)]
    recs.append(REC_DIRECT)
    p = ipo_notify.build_preview_payloads(date(2026, 12, 22), recs, date(2026, 12, 21), CFG)
    assert len(p) == 2 and len(p[0]["embeds"]) == 10 and len(p[1]["embeds"]) == 3
    assert "content" not in p[1]
    assert p[0]["embeds"][0]["title"].startswith(u"\U0001F195 [000A]")
    assert p[1]["embeds"][-1]["title"].startswith(u"\U0001F195 [646A]")  # 吸収金額 null は末尾


def test_morning_payload():
    p = ipo_notify.build_morning_payloads(date(2026, 12, 22), [REC_711A, REC_DIRECT], CFG)
    assert len(p) == 1
    lines = p[0]["content"].split("\n")
    assert lines[0] == u"\U0001F514 **本日 12/22(火) 上場 2社**(初値決定までは成行注文不可)"
    assert lines[1] == (u"・[711A] ユニテックフーズ（株） スタンダード 公開価格1,250円 吸収26.0億(中型) "
                        u"時価総額78.8億 <https://kabutan.jp/stock/?code=711A>")
    assert lines[2] == (u"・[646A] クラサスケミカル（株） スタンダード 直接上場 参考値段200円 "
                        u"時価総額- <https://kabutan.jp/stock/?code=646A>")


def test_morning_splits_over_2000_chars():
    recs = [dict(REC_711A, code="{:03d}A".format(i)) for i in range(30)]
    p = ipo_notify.build_morning_payloads(date(2026, 12, 22), recs, CFG)
    assert len(p) >= 2
    assert all(len(x["content"]) <= 2000 for x in p)
    assert sum(x["content"].count(u"・[") for x in p) == 30


def test_send_payloads_raises_on_error(monkeypatch):
    class Res(object):
        status_code = 400
        text = "bad"
    monkeypatch.setattr(ipo_notify.notify, "_post_with_retry", lambda url, payload: Res())
    try:
        ipo_notify.send_payloads([{"content": "x"}], "https://example.invalid")
    except RuntimeError as e:
        assert "400" in str(e)
    else:
        assert False, "RuntimeError が出るはず"
