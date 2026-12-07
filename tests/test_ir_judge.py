# -*- coding: utf-8 -*-
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from collector import ir_filter, ir_judge

CONFIG = ir_filter.load_config()


def _resp(**kw):
    base = {"judgement": "neutral", "category": "earnings_revision", "strength": 1,
            "summary": u"…", "key_numbers": [u"営業利益 △133→△50百万円"], "reason": u"…",
            "revision": {"metric": u"営業利益", "before": -133, "after": -50, "unit": u"百万円"}}
    base.update(kw)
    return base


def _rev(b, a):
    return ir_judge.apply_rules(_resp(revision={"metric": u"営業利益", "before": b, "after": a, "unit": u"百万円"}), CONFIG)


# ---- §5.8 固定ケース ----

def test_ケースA_CaSy赤字縮小はルールでpositive2():
    r = ir_judge.apply_rules(_resp(), CONFIG)
    assert r == {"judgement": "positive", "strength": 2, "strength_source": "rule"}


def test_ケースB_増配はLLMの値を採用():
    r = ir_judge.apply_rules(_resp(judgement="positive", category="dividend", strength=3, revision=None), CONFIG)
    assert r == {"judgement": "positive", "strength": 3, "strength_source": "llm"}


def test_業績修正ルールの境界():
    assert _rev(443, 653)["strength"] == 3                    # +47%
    assert _rev(1000, 1300) == {"judgement": "positive", "strength": 3, "strength_source": "rule"}
    assert _rev(1000, 1100)["strength"] == 2
    assert _rev(1000, 1050)["strength"] == 1
    assert _rev(1000, 1000)["judgement"] == "neutral"
    assert _rev(1000, 950) == {"judgement": "negative", "strength": 1, "strength_source": "rule"}
    assert _rev(1000, 800)["strength"] == 2 and _rev(1000, 800)["judgement"] == "negative"
    assert _rev(1000, -10) == {"judgement": "negative", "strength": 3, "strength_source": "rule"}
    assert _rev(0, 10)["strength"] == 3
    assert _rev(-100, 10) == {"judgement": "positive", "strength": 3, "strength_source": "rule"}
    assert _rev(-100, -80) == {"judgement": "positive", "strength": 1, "strength_source": "rule"}
    assert _rev(-100, -200) == {"judgement": "negative", "strength": 2, "strength_source": "rule"}


def test_業績修正でもrevisionがnullならLLMの値():
    r = ir_judge.apply_rules(_resp(judgement="positive", strength=2, revision=None), CONFIG)
    assert r["strength_source"] == "llm" and r["strength"] == 2


def test_文字数の切り詰め():
    out = ir_judge.postprocess(_resp(summary=u"あ" * 200, reason=u"い" * 100,
                                     key_numbers=[u"う" * 50, "b", "c", "d"]))
    assert len(out["summary"]) == 120 and len(out["reason"]) == 60
    assert len(out["key_numbers"]) == 3 and len(out["key_numbers"][0]) == 40


def test_中継URLから直接URLを取り出す():
    assert ir_judge.direct_pdf_url("https://webapi.yanoshin.jp/rd.php?https://x/y.pdf") == "https://x/y.pdf"
    assert ir_judge.direct_pdf_url("https://x/y.pdf") == "https://x/y.pdf"


def test_ユーザーメッセージの形式():
    cand = {"company": u"Ｇ－ＣａＳｙ", "code": "9215", "title": u"業績予想の修正に関するお知らせ",
            "published_at": "2026-10-15T17:00:00+09:00"}
    msg = ir_judge.build_user_message(cand, u"本文")
    assert msg == u"会社名: Ｇ－ＣａＳｙ(9215)\nタイトル: 業績予想の修正に関するお知らせ\n公表日時: 2026-10-15 17:00\n--- 本文 ---\n本文"


def test_フォールバックはHaikuで使わない():
    assert not ir_judge.uses_fallbacks("claude-haiku-5-5")
    assert ir_judge.uses_fallbacks("claude-opus-5-5")


def test_システムプロンプトに日時を入れない():
    import re
    assert not re.search(r"20\d\d-\d\d-\d\d", ir_judge.SYSTEM_PROMPT)


# ---- Claude呼び出しのモック ----

class _Block(object):
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _Usage(object):
    input_tokens = 2000
    output_tokens = 300
    cache_creation_input_tokens = 0
    cache_read_input_tokens = 600


class _Resp(object):
    def __init__(self, body, stop_reason="end_turn"):
        self.model = "claude-haiku-5-5"
        self.stop_reason = stop_reason
        self.content = [_Block(body)]
        self.usage = _Usage()


class _Client(object):
    def __init__(self, resp):
        self.calls = []
        outer = self

        class _M(object):
            def create(self, **kw):
                outer.calls.append(kw)
                return resp
        self.messages = _M()


CAND = {"id": "tdnet:1285625", "code": "9215", "company": u"Ｇ－ＣａＳｙ",
        "title": u"業績予想の修正に関するお知らせ", "url": "https://x/y.pdf", "markets": u"東",
        "published_at": "2026-10-15T17:00:00+09:00", "matched_category": "earnings_revision"}
TEXT = u"業績予想の修正" * 30


def _judge_with(monkeypatch, resp):
    monkeypatch.setattr(ir_judge, "fetch_pdf", lambda url: b"pdf")
    monkeypatch.setattr(ir_judge, "extract_text", lambda b, p, c: TEXT)
    client = _Client(resp)
    return ir_judge.judge(CAND, CONFIG, client=client), client


def test_judgeでルール上書きされたレコードができる(monkeypatch):
    rec, client = _judge_with(monkeypatch, _Resp(json.dumps(_resp(), ensure_ascii=False)))
    assert rec["status"] == "judged"
    assert (rec["judgement"], rec["strength"], rec["strength_source"]) == ("positive", 2, "rule")
    assert rec["model"] == "claude-haiku-5-5"
    assert rec["input_tokens"] == 2600 and rec["output_tokens"] == 300
    kw = client.calls[0]
    assert kw["model"] == "claude-haiku-5-5"
    assert "thinking" not in kw and "temperature" not in kw and "fallbacks" not in kw
    assert kw["output_config"]["effort"] == "low"
    assert kw["messages"][-1]["role"] == "user"


def test_拒否はskipped_refusal(monkeypatch):
    rec, _ = _judge_with(monkeypatch, _Resp("{}", stop_reason="refusal"))
    assert rec["status"] == "skipped" and rec["skip_reason"] == "refusal"
    assert rec["output_tokens"] == 300


def test_enum外の値はinvalid_response(monkeypatch):
    rec, _ = _judge_with(monkeypatch, _Resp(json.dumps(_resp(strength=5))))
    assert rec["skip_reason"] == "invalid_response"


def test_壊れたJSONはinvalid_response(monkeypatch):
    rec, _ = _judge_with(monkeypatch, _Resp("{not json"))
    assert rec["skip_reason"] == "invalid_response"


def test_PDF404はpdf_not_found(monkeypatch):
    class R(object):
        status_code = 404
    monkeypatch.setattr(ir_judge.requests, "get", lambda *a, **k: R())
    with pytest.raises(ir_judge.SkipJudgement) as e:
        ir_judge.fetch_pdf("https://x/y.pdf")
    assert e.value.reason == "pdf_not_found"


def test_PDFの5xxは一時エラー(monkeypatch):
    class R(object):
        status_code = 503
    monkeypatch.setattr(ir_judge.requests, "get", lambda *a, **k: R())
    with pytest.raises(ir_judge.TransientError):
        ir_judge.fetch_pdf("https://x/y.pdf")


def test_壊れたPDFはpdf_parse_error():
    with pytest.raises(ir_judge.SkipJudgement) as e:
        ir_judge.extract_text(b"not a pdf", 5, 8000)
    assert e.value.reason == "pdf_parse_error"
