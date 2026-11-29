# -*- coding: utf-8 -*-
"""好材料IR通知: PDF本文の取り出し・Claudeによる判定・業績修正の強度ルール(設計書 §5.3〜5.5)。

デバッグ用CLI(1件だけ判定して標準出力に出す。ファイルには書かない):
    python -m collector.ir_judge --url <PDF URL> --company <会社名> --code <4桁> --title <タイトル>
"""
import argparse
import io
import json
import os
import re
import sys
from datetime import datetime

import requests

from collector.ir_filter import direct_pdf_url  # noqa: F401  (公開関数として再エクスポート)
from collector.sources.edinet import JST

USER_AGENT = "disclosure_radar/1.0 (personal research)"

SYSTEM_PROMPT = """あなたは日本株の適時開示を読み、株価への短期的な影響を判定するアナリストです。
渡された適時開示の本文を読み、翌営業日の株価にプラスに働く内容かを判定してJSONで返してください。

判定(judgement):
- positive: 翌営業日の株価にプラスに働く可能性が高い(上方修正、増配、大型受注、自社株買い、TOBへの賛同など)
- negative: マイナスに働く可能性が高い(下方修正、減配、優待廃止、希薄化など)
- neutral: どちらとも言えない、影響が小さい、または本文から判断できない
判断に迷う場合は neutral にしてください。

分類(category): earnings_revision(業績予想の修正、予想と実績の差異) / dividend(配当) /
order_contract(受注・契約) / alliance(業務・資本提携) / buyback(自己株式取得) /
shareholder_benefit(株主優待) / stock_split(株式分割) / tob(公開買付け) /
approval(許認可・承認・採択・特許) / other(その他)

強度(strength)は影響の大きさ(プラスでもマイナスでも)を1〜3で付けてください:
- 配当: 年間配当の増加率20%以上、初配、復配は3 / 増加率5%以上20%未満は2 / それ以外は1
- 受注・契約: 金額が直近の通期売上高の10%以上は3 / 3%以上10%未満は2 / 3%未満または金額不明は1
- 自己株式取得: 取得株数の上限が発行済株式数(自己株式を除く)の3%以上は3 / 1%以上3%未満は2 / 1%未満は1
- 株主優待: 新設は2 / 拡充は1(縮小・廃止は negative)
- 株式分割: 2
- 公開買付け: 対象会社として賛同し、買付価格が直前終値より20%以上高いものは3 / 賛同でプレミアム20%未満は2 /
  買付者側の開示、反対表明は neutral で1
- 業務・資本提携: 相手が大手企業(東証プライム上場または売上高1兆円以上)で資本の移動を伴うものは2 / それ以外は1
- 許認可・承認・採択・特許: 医薬品・医療機器の製造販売承認、または金額が売上高の10%以上の採択は2 / それ以外は1
- 業績修正: 下の revision を正しく埋めてください(強度はプログラム側で計算します)。revision を埋められない場合のみ
  影響の大きさで判断してください
- その他: 影響の大きさで判断してください

revision: category が earnings_revision のときだけ、修正前(または予想)と修正後(または実績)の利益を入れてください。
- 利益の種類は 営業利益 → 経常利益 → 税引前利益 → 当期純利益 の順で、本文にある最初のものを使ってください
- 通期の数字を優先し、通期が無い場合だけ中間期などの数字を使ってください
- 「△」「▲」は負の数です。before と after は同じ単位にし、unit にその単位(例: 百万円)を入れてください
- 修正前が「未定」「-」など数字が無い場合、または業績修正以外の開示では null にしてください

summary: 何が起きたかを数字を入れて120字以内で。
key_numbers: 判断の根拠になる数字を最大3個(例:「営業利益 443→653百万円(+47%)」「受注額 12億円(売上高の18%)」)。
reason: 判定の理由を60字以内で。
本文に書かれていないことを推測で補わないでください。"""

CATEGORIES = ["earnings_revision", "dividend", "order_contract", "alliance",
              "buyback", "shareholder_benefit", "stock_split", "tob",
              "approval", "other"]
METRICS = ["営業利益", "経常利益", "税引前利益", "当期純利益"]

JUDGE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["judgement", "category", "strength", "summary", "key_numbers", "reason", "revision"],
    "properties": {
        "judgement": {"type": "string", "enum": ["positive", "negative", "neutral"]},
        "category": {"type": "string", "enum": CATEGORIES},
        "strength": {"type": "integer", "enum": [1, 2, 3]},
        "summary": {"type": "string"},
        "key_numbers": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
        "revision": {
            "anyOf": [
                {"type": "null"},
                {"type": "object", "additionalProperties": False,
                 "required": ["metric", "before", "after", "unit"],
                 "properties": {
                     "metric": {"type": "string", "enum": METRICS},
                     "before": {"type": "number"},
                     "after": {"type": "number"},
                     "unit": {"type": "string"}}},
            ]
        },
    },
}

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_CJK = re.compile(u"[぀-鿿]")


class SkipJudgement(Exception):
    """記録して先へ進む失敗。reason 属性に skip_reason を持つ。"""

    def __init__(self, reason, detail="", usage=None):
        Exception.__init__(self, "{} {}".format(reason, detail).strip())
        self.reason = reason
        self.usage = usage  # Claudeが応答した後の失敗ならトークン数(費用の集計用)


class TransientError(Exception):
    """記録せず次回に回す失敗(PDFの一時エラー)。"""


class ApiUnavailable(Exception):
    """この実行での判定を打ち切る失敗。fatal=True は設定エラー(exit 1 にする)。"""

    def __init__(self, message, fatal=False):
        Exception.__init__(self, message)
        self.fatal = fatal


def now_iso():
    return datetime.now(JST).strftime("%Y-%m-%dT%H:%M:%S+09:00")


# ---- PDF ----

def fetch_pdf(url):
    """§5.5 の1〜2。404 は SkipJudgement、その他の失敗は TransientError。"""
    try:
        res = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
    except requests.RequestException as e:
        raise TransientError("{}: {}".format(type(e).__name__, e))
    if res.status_code == 404:
        raise SkipJudgement("pdf_not_found")
    if res.status_code != 200:
        raise TransientError("HTTP {}".format(res.status_code))
    return res.content


def extract_text(pdf_bytes, max_pages, max_chars):
    """§5.5 の3〜7。本文テキストを返す。"""
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        total_pages = len(reader.pages)
        read_pages = min(total_pages, max_pages)
        parts = []
        for i in range(read_pages):
            parts.append(reader.pages[i].extract_text() or "")
    except Exception as e:  # pypdf は壊れたPDFで様々な例外を出す
        raise SkipJudgement("pdf_parse_error", type(e).__name__)

    text = "\n".join(parts)
    lines = [line.rstrip() for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()

    truncated = total_pages > max_pages
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True
    if len(_CJK.findall(text)) < 100:
        raise SkipJudgement("pdf_text_empty")
    if truncated:
        text += u"\n（以下省略：全{}ページ中 先頭{}ページ、{}字まで）".format(total_pages, read_pages, max_chars)
    return text


# ---- Claude ----

def build_user_message(candidate, text):
    pub = candidate["published_at"]
    return u"会社名: {}({})\nタイトル: {}\n公表日時: {} {}\n--- 本文 ---\n{}".format(
        candidate["company"], candidate["code"], candidate["title"], pub[:10], pub[11:16], text)


def uses_fallbacks(model):
    return model.startswith(("claude-opus", "claude-sonnet", "claude-fable"))


def call_claude(candidate, text, config, client=None):
    """§5.3。(応答JSON, {"model", "input_tokens", "output_tokens"}) を返す。"""
    import anthropic

    if client is None:
        client = anthropic.Anthropic(timeout=config["timeout_sec"])  # ANTHROPIC_API_KEY は環境変数から
    common = dict(
        model=config["model"],
        max_tokens=config["max_tokens"],
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": build_user_message(candidate, text)}],
        output_config={"effort": config["effort"],
                       "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
    )
    try:
        if uses_fallbacks(config["model"]):
            try:
                resp = client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **common)
            except anthropic.BadRequestError:
                resp = client.messages.create(**common)
        else:
            resp = client.messages.create(**common)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.NotFoundError) as e:
        raise ApiUnavailable("Claude API 設定エラー: {}".format(type(e).__name__), fatal=True)
    except anthropic.BadRequestError as e:
        print("[warn] 400 {}: {}".format(candidate["id"], str(e)[:200]))
        raise SkipJudgement("api_bad_request")
    except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError) as e:
        raise ApiUnavailable("Claude API 一時障害で打ち切り: {}".format(type(e).__name__))
    except anthropic.APIStatusError as e:
        if getattr(e, "status_code", 0) >= 500:
            raise ApiUnavailable("Claude API 一時障害で打ち切り: {}".format(type(e).__name__))
        raise

    usage = {"model": resp.model,
             "input_tokens": _total_input_tokens(resp.usage),
             "output_tokens": resp.usage.output_tokens}
    if resp.stop_reason == "refusal":
        raise SkipJudgement("refusal", usage=usage)
    if resp.stop_reason != "end_turn":
        print("[warn] 応答不正 {}: stop_reason={}".format(candidate["id"], resp.stop_reason))
        raise SkipJudgement("invalid_response", usage=usage)
    try:
        body = next(b.text for b in resp.content if b.type == "text")
        data = json.loads(body)
        validate_response(data)
    except (StopIteration, ValueError, KeyError, TypeError):
        print("[warn] 応答不正 {}".format(candidate["id"]))
        raise SkipJudgement("invalid_response", usage=usage)
    return data, usage


def _total_input_tokens(usage):
    # キャッシュ分も含めた入力トークン(費用の概算用)
    total = usage.input_tokens or 0
    for name in ("cache_creation_input_tokens", "cache_read_input_tokens"):
        total += getattr(usage, name, 0) or 0
    return total


def validate_response(data):
    """必須キー・enumを確認する。不正なら ValueError。"""
    if not isinstance(data, dict):
        raise ValueError("not object")
    for key in JUDGE_SCHEMA["required"]:
        if key not in data:
            raise ValueError("missing " + key)
    if data["judgement"] not in ("positive", "negative", "neutral"):
        raise ValueError("judgement")
    if data["category"] not in CATEGORIES:
        raise ValueError("category")
    if data["strength"] not in (1, 2, 3) or isinstance(data["strength"], bool):
        raise ValueError("strength")
    if not isinstance(data["key_numbers"], list):
        raise ValueError("key_numbers")
    rev = data["revision"]
    if rev is not None:
        if not isinstance(rev, dict) or rev.get("metric") not in METRICS:
            raise ValueError("revision")
        for k in ("before", "after"):
            if not isinstance(rev.get(k), (int, float)) or isinstance(rev.get(k), bool):
                raise ValueError("revision " + k)


# ---- ルール ----

def apply_rules(resp, config):
    """§5.4。業績修正は revision の数字からコードで判定と強度を決める。"""
    th = config["revision_thresholds"]
    rev = resp.get("revision")
    if resp.get("category") != "earnings_revision" or rev is None:
        return {"judgement": resp["judgement"], "strength": resp["strength"], "strength_source": "llm"}

    b = float(rev["before"])
    a = float(rev["after"])
    if b > 0:
        r = (a - b) / b
        if r >= th["strong"]:
            j, s = "positive", 3
        elif r >= th["medium"]:
            j, s = "positive", 2
        elif r > 0:
            j, s = "positive", 1
        elif r == 0:
            j, s = "neutral", 1
        elif r > -th["medium"]:
            j, s = "negative", 1
        elif r > -th["strong"]:
            j, s = "negative", 2
        else:
            j, s = "negative", 3
    elif b == 0:
        if a > 0:
            j, s = "positive", 3
        elif a == 0:
            j, s = "neutral", 1
        else:
            j, s = "negative", 2
    else:
        if a > 0:
            j, s = "positive", 3  # 黒字転換
        else:
            improve = (a - b) / abs(b)  # 赤字の縮小率。正なら改善
            if improve >= th["loss_shrink"]:
                j, s = "positive", 2
            elif improve > 0:
                j, s = "positive", 1
            elif improve == 0:
                j, s = "neutral", 1
            elif improve > -th["loss_shrink"]:
                j, s = "negative", 1
            else:
                j, s = "negative", 2
    return {"judgement": j, "strength": s, "strength_source": "rule"}


def postprocess(resp):
    """文字数の切り詰め(スキーマの maxLength は構造化出力で使えないので後処理で行う)。"""
    out = dict(resp)
    out["summary"] = (resp.get("summary") or "")[:120]
    out["reason"] = (resp.get("reason") or "")[:60]
    out["key_numbers"] = [str(k)[:40] for k in (resp.get("key_numbers") or [])[:3]]
    return out


# ---- まとめ ----

def _empty_record(candidate):
    rec = dict(candidate)
    rec.update({
        "status": None, "skip_reason": None, "judgement": None, "category": None,
        "strength": None, "strength_source": None, "summary": None, "key_numbers": None,
        "reason": None, "revision": None, "model": None, "input_tokens": None,
        "output_tokens": None, "notified": False, "notify_skip_reason": None,
        "judged_at": None,
    })
    return rec


def judge(candidate, config, text_cache_dir=None, client=None):
    """1件を判定して §4.2.1 のレコードを返す。

    SkipJudgement は status="skipped" のレコードにして返す。
    TransientError / ApiUnavailable はそのまま呼び出し元へ投げる(記録しない)。
    """
    rec = _empty_record(candidate)
    usage = None
    try:
        pdf = fetch_pdf(candidate["url"])
        text = extract_text(pdf, config["pdf_max_pages"], config["pdf_max_chars"])
        if text_cache_dir:
            os.makedirs(text_cache_dir, exist_ok=True)
            tid = candidate["id"].split(":", 1)[-1]
            with io.open(os.path.join(text_cache_dir, tid + ".txt"), "w", encoding="utf-8") as f:
                f.write(text)
        resp, usage = call_claude(candidate, text, config, client=client)
    except SkipJudgement as e:
        rec["status"] = "skipped"
        rec["skip_reason"] = e.reason
        rec["judged_at"] = now_iso()
        if e.usage:
            rec.update(e.usage)
        return rec

    resp = postprocess(resp)
    rule = apply_rules(resp, config)
    rec.update({
        "status": "judged",
        "judgement": rule["judgement"],
        "category": resp["category"],
        "strength": rule["strength"],
        "strength_source": rule["strength_source"],
        "summary": resp["summary"],
        "key_numbers": resp["key_numbers"],
        "reason": resp["reason"],
        "revision": resp["revision"],
        "judged_at": now_iso(),
    })
    if usage:
        rec.update(usage)
    return rec


def _main():
    from collector.ir_filter import load_config
    from collector.run import load_dotenv

    p = argparse.ArgumentParser(description="IR1件をClaudeで判定して表示する(保存しない)")
    p.add_argument("--url", required=True)
    p.add_argument("--company", required=True)
    p.add_argument("--code", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--published-at", default=None, help="YYYY-MM-DDTHH:MM:SS+09:00(省略時は現在時刻)")
    args = p.parse_args()

    load_dotenv()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("[error] ANTHROPIC_API_KEY 未設定")
        sys.exit(1)
    candidate = {
        "id": "tdnet:manual", "code": args.code, "company": args.company, "title": args.title,
        "url": direct_pdf_url(args.url), "markets": "東",
        "published_at": args.published_at or now_iso(), "matched_category": "manual",
    }
    rec = judge(candidate, load_config())
    print(json.dumps(rec, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _main()
