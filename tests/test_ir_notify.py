# -*- coding: utf-8 -*-
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from collector import notify


def _rec(id_="tdnet:1", strength=2, pub="2026-10-15T17:00:00+09:00", **kw):
    r = {"id": id_, "code": "9215", "company": u"Ｇ－ＣａＳｙ", "title": u"業績予想の修正に関するお知らせ",
         "url": "https://x/y.pdf", "published_at": pub, "category": "earnings_revision",
         "strength": strength, "summary": u"通期予想を修正。", "model": "claude-haiku-5-5",
         "key_numbers": [u"営業利益 △133→△50百万円"],
         "revision": {"metric": u"営業利益", "before": -133, "after": -50, "unit": u"百万円"}}
    r.update(kw)
    return r


def test_金額の表示():
    assert notify._format_amount(1000) == "1,000"
    assert notify._format_amount(-133) == u"△133"
    assert notify._format_amount(12.5) == "12.5"
    assert notify._format_amount(-50.0) == u"△50"


def test_embedの形():
    e = notify._to_ir_embed(_rec())
    assert e["title"] == u"📈 業績上方修正 ★★☆ | [9215] Ｇ－ＣａＳｙ"
    assert e["color"] == 0x66BB6A
    lines = e["description"].split("\n")
    assert lines[0] == u"**営業利益 △133→△50百万円(赤字縮小)**"
    assert lines[2] == u"・営業利益 △133→△50百万円"
    assert lines[-1] == u"公表 10/15 17:00 ・ 業績予想の修正に関するお知らせ"
    assert e["footer"]["text"] == u"判定: claude-haiku-5-5 ・ 参考情報(売買推奨ではありません)"


def test_増益率と黒字転換の表示():
    e = notify._to_ir_embed(_rec(strength=3, revision={"metric": u"営業利益", "before": 443, "after": 653, "unit": u"百万円"}))
    assert e["description"].startswith(u"**営業利益 443→653百万円(+47.4%)**")
    assert e["color"] == 0x2E7D32
    e = notify._to_ir_embed(_rec(revision={"metric": u"経常利益", "before": -10, "after": 5, "unit": u"億円"}))
    assert u"黒字転換" in e["description"]


class _Res(object):
    def __init__(self, code, body=None):
        self.status_code = code
        self._body = body or {}

    def json(self):
        return self._body


def test_10件ずつ送り強度順に並べ上限超過を書く(monkeypatch):
    posts = []
    monkeypatch.setattr(notify.time, "sleep", lambda s: None)
    monkeypatch.setattr(notify.requests, "post", lambda url, json, timeout: posts.append(json) or _Res(204))
    recs = [_rec(id_="tdnet:%d" % i, strength=2 + (i % 2)) for i in range(25)]
    sent = notify.send_ir_alerts(recs, "https://hook", max_alerts=20)
    assert len(sent) == 20 and len(posts) == 2
    assert all(len(p["embeds"]) == 10 for p in posts)
    assert u"★★★" in posts[0]["embeds"][0]["title"]
    assert posts[-1]["content"] == u"ほか5件の好材料IRは件数上限のため省略しました"


def test_429は待って1回再送(monkeypatch):
    seq = [_Res(429, {"retry_after": 0.5}), _Res(204)]
    waits = []
    monkeypatch.setattr(notify.time, "sleep", lambda s: waits.append(s))
    monkeypatch.setattr(notify.requests, "post", lambda url, json, timeout: seq.pop(0))
    assert notify.send_ir_alerts([_rec()], "https://hook") == ["tdnet:1"]
    assert waits == [0.5]


def test_送信失敗で送れた分のidを持って例外(monkeypatch):
    seq = [_Res(204), _Res(500)]
    monkeypatch.setattr(notify.time, "sleep", lambda s: None)
    monkeypatch.setattr(notify.requests, "post", lambda url, json, timeout: seq.pop(0))
    recs = [_rec(id_="tdnet:%d" % i) for i in range(15)]
    with pytest.raises(notify.IrSendError) as e:
        notify.send_ir_alerts(recs, "https://hook")
    assert len(e.value.sent_ids) == 10
