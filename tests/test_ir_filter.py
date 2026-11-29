# -*- coding: utf-8 -*-
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector import ir_filter
from collector.sources.edinet import JST

CONFIG = ir_filter.load_config()
NOW = datetime(2026, 10, 16, 1, 30, tzinfo=JST)


def _doc(id_="1285625", code="92150", markets=u"東", title=u"業績予想の修正に関するお知らせ",
         pubdate="2026-10-15 17:00:00"):
    return {"id": id_, "company_code": code, "company_name": u"Ｇ－ＣａＳｙ", "title": title,
            "markets_string": markets, "pubdate": pubdate,
            "document_url": "https://webapi.yanoshin.jp/rd.php?https://www.release.tdnet.info/inbs/140120261008548131.pdf"}


def test_名証単独上場は候補にしない():
    assert ir_filter.select_candidates([_doc(code="418A0", markets=u"名")], CONFIG, NOW) == []


def test_TOKYO_PRO_Marketは候補にしない():
    doc = _doc(code="506A0")
    doc["company_name"] = u"Ｐ－シンカナース"
    assert ir_filter.select_candidates([doc], CONFIG, NOW) == []


def test_東証の業績修正は候補になる():
    cands = ir_filter.select_candidates([_doc()], CONFIG, NOW)
    assert len(cands) == 1
    c = cands[0]
    assert c["matched_category"] == "earnings_revision"
    assert c["code"] == "9215"
    assert c["id"] == "tdnet:1285625"
    assert c["url"] == "https://www.release.tdnet.info/inbs/140120261008548131.pdf"
    assert c["published_at"] == "2026-10-15T17:00:00+09:00"


def test_タイトル判定の実例():
    m = lambda t: ir_filter.match_category(t, CONFIG)
    assert m(u"通期業績予想の修正に関するお知らせ") == "earnings_revision"
    assert m(u"個別業績の前期実績値との差異に関するお知らせ") is None
    assert m(u"自己株式の取得結果および取得終了に関するお知らせ") is None
    assert m(u"2026年８月期 決算短信〔日本基準〕（連結）") is None
    assert m(u"財務上の特約が付されたコミットメントライン契約の締結に関するお知らせ") is None
    assert m(u"配当予想の修正（増配）並びに株主優待制度の変更及び拡充に関するお知らせ") == "dividend"
    assert m(u"業績予想（連結・個別）と実績値との差異に関するお知らせ") == "earnings_revision"
    assert m(u"…公開買付けに関する賛同の意見表明及び応募推奨のお知らせ") == "tob"


def test_コードが短い開示とid重複を落とす():
    docs = [_doc(code=""), _doc(), _doc()]
    assert len(ir_filter.select_candidates(docs, CONFIG, NOW)) == 1


def test_max_age_hoursより古いIRは落とす_バックフィルでは残す():
    old = _doc(pubdate="2026-10-12 15:00:00")  # NOWの82.5時間前
    assert ir_filter.select_candidates([old], CONFIG, NOW) == []
    assert len(ir_filter.select_candidates([old], CONFIG, NOW, ignore_age=True)) == 1


def test_日付をまたいで遅れても前日分の候補を拾う():
    # cronが翌日深夜にずれても、前日17時のIRは80時間以内なので候補に残る
    late = datetime(2026, 10, 17, 6, 0, tzinfo=JST)
    assert len(ir_filter.select_candidates([_doc()], CONFIG, late)) == 1
