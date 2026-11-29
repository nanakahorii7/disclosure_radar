# -*- coding: utf-8 -*-
"""好材料IR通知: TDnet一覧からタイトルのキーワードで判定候補を絞る(設計書 §5.2)。

タイトルだけでは上方修正と下方修正を区別できないので、ここでは「Claudeに読ませる価値があるか」
だけを判定する。好材料かどうかの判断は ir_judge が本文を読んで行う。
"""
import os
import re
from datetime import datetime, timedelta

import yaml

from collector.sources.edinet import JST

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(_ROOT, "config", "ir.yml")


def load_config(path=CONFIG_PATH):
    with open(path, encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("ir") or {}


def direct_pdf_url(document_url):
    """やのしんの中継URL(rd.php?<実URL>)から実URLを取り出す。中継でなければそのまま返す。"""
    url = document_url or ""
    marker = "rd.php?"
    pos = url.find(marker)
    if pos >= 0:
        return url[pos + len(marker):]
    return url


def _published_at(pubdate):
    # やのしんAPIは "YYYY-MM-DD HH:MM:SS"(JST)固定長
    return "{}T{}+09:00".format(pubdate[:10], pubdate[11:19])


def to_candidate(doc):
    """Tdnet辞書 → §4.2.1 の前半フィールド(id〜published_at)。"""
    code5 = (doc.get("company_code") or "").strip()
    return {
        "id": "tdnet:{}".format((doc.get("id") or "").strip()),
        "code": code5[:4],
        "company": (doc.get("company_name") or "").strip(),
        "title": (doc.get("title") or "").strip(),
        "url": direct_pdf_url(doc.get("document_url")),
        "markets": doc.get("markets_string") or "",
        "published_at": _published_at((doc.get("pubdate") or "").strip()),
    }


def is_excluded_company(company, config):
    """会社名の接頭辞で除外する銘柄か(TOKYO PRO Market の「Ｐ－」など)。"""
    return any(company.startswith(p) for p in (config.get("exclude_company_prefixes") or []))


def match_category(title, config):
    """§5.2 の除外/包含判定。除外または包含パターンに無ければ None。上から最初にヒットしたカテゴリを返す。"""
    if re.search(config["exclude_title_regex"], title):
        return None
    for category, pattern in config["include_title_regex"]:
        if re.search(pattern, title):
            return category
    return None


def _parse_iso(value):
    # Python 3.7でも動くように fromisoformat を使わず、+09:00 固定として読む
    return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=JST)


def select_candidates(docs, config, now, ignore_age=False):
    """§5.2 の全条件と max_age_hours で候補に絞る。matched_category を付け、id 重複は落とす。"""
    oldest = now - timedelta(hours=config["max_age_hours"])
    result = []
    seen = set()
    for doc in docs:
        code5 = (doc.get("company_code") or "").strip()
        if len(code5) < 5:
            continue
        if not (doc.get("id") or "").strip():
            continue
        pubdate = (doc.get("pubdate") or "").strip()
        if len(pubdate) < 19:
            continue
        if config.get("require_tse", True) and "東" not in (doc.get("markets_string") or ""):
            continue
        if is_excluded_company((doc.get("company_name") or "").strip(), config):
            continue
        category = match_category((doc.get("title") or "").strip(), config)
        if category is None:
            continue
        cand = to_candidate(doc)
        if cand["id"] in seen:
            continue
        if not ignore_age and _parse_iso(cand["published_at"]) < oldest:
            continue
        seen.add(cand["id"])
        cand["matched_category"] = category
        result.append(cand)
    return result
