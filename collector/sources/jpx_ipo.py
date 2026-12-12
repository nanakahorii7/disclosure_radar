# -*- coding: utf-8 -*-
"""JPX「新規上場会社情報」ページと会社概要PDFの取得・解析(設計書: docs/設計書_IPO通知.md §4.2・§5.2)。

ページの表は1銘柄が2行(<tr>)に分かれている(上場日・会社名セルが rowspan=2)。
テクニカル上場(会社名末尾が「*」)は実質的な新規公開ではないので解析段階で捨てる。
"""
import io
import re
import unicodedata

import requests
from bs4 import BeautifulSoup

from collector.sources.pts import USER_AGENT

JPX_BASE = "https://www.jpx.co.jp"

_MISSING = ("", "-", "―", "－", "−", "—")
_DATE_RE = re.compile(r"^\d{4}/\d{2}/\d{2}$")
_DATE_IN_TEXT_RE = re.compile(r"(\d{4})/(\d{2})/(\d{2})")
_RANGE_RE = re.compile(r"(\d[\d,]*)\s*[~〜]\s*(\d[\d,]*)")
_SECONDARY_RE = re.compile(r"^([\d,.]*)\s*(?:\(OA([\d,.]+)\))?$")


class JpxParseError(ValueError):
    """JPXページの構造が想定と違う。"""


def fetch_new_listings_html(url, timeout=30):
    res = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    res.raise_for_status()
    res.encoding = "utf-8"
    return res.text


def _norm(text):
    return unicodedata.normalize("NFKC", text or "").strip()


def _to_int(text):
    """'1,250' → 1250。値なしは None。"""
    t = _norm(text).replace(",", "")
    if t in _MISSING:
        return None
    m = re.match(r"^\d+", t)
    return int(m.group(0)) if m else None


def _kshares(text):
    """千株表記 '1,507.9' → 1507900 株。値なしは 0。浮動小数誤差を避けるため round する。"""
    t = _norm(text).replace(",", "")
    if t in _MISSING:
        return 0
    return int(round(float(t) * 1000))


def _iso_date(y, m, d):
    return "{}-{}-{}".format(y, m, d)


def _parse_pair(row1, row2):
    c1 = row1.find_all("td")
    c2 = row2.find_all("td")
    if len(c1) < 8 or len(c2) < 6:
        raise JpxParseError("JPXページの構造が想定と違う(セル数 {} / {})".format(len(c1), len(c2)))

    # 上場日・承認日
    parts = [p.strip() for p in c1[0].get_text("\n").split("\n") if p.strip()]
    listing_date_raw = parts[0] if parts else ""
    approval_date = None
    for p in parts[1:]:
        m = _DATE_IN_TEXT_RE.search(_norm(p))
        if m:
            approval_date = _iso_date(*m.groups())
            break
    norm_date = _norm(listing_date_raw)
    listing_date = None
    if _DATE_RE.match(norm_date):
        listing_date = norm_date.replace("/", "-")

    # 会社名(テクニカル上場は末尾に「*」)
    link = c1[1].find("a")
    company = (link.get_text() if link else c1[1].get_text()).strip()
    if company.endswith("*"):
        return None

    code = _norm(c1[2].get_text())

    outline_url = None
    a = c1[3].find("a")
    if a and a.get("href"):
        href = a["href"].strip()
        outline_url = JPX_BASE + href if href.startswith("/") else href

    price_range_low = price_range_high = None
    m = _RANGE_RE.search(_norm(c1[5].get_text()))
    if m:
        price_range_low = int(m.group(1).replace(",", ""))
        price_range_high = int(m.group(2).replace(",", ""))

    price_text = _norm(c2[3].get_text())
    direct_listing = "(注9)" in price_text
    offer_price = reference_price = None
    if direct_listing:
        reference_price = _to_int(price_text)
    else:
        offer_price = _to_int(price_text)

    secondary_shares = oa_shares = 0
    sec_text = _norm(c2[4].get_text())
    if sec_text not in _MISSING:
        m = _SECONDARY_RE.match(sec_text.replace(" ", ""))
        if not m:
            raise JpxParseError("売出欄を解析できない: {!r} ({})".format(sec_text, code))
        secondary_shares = _kshares(m.group(1))
        oa_shares = _kshares(m.group(2)) if m.group(2) else 0

    return {
        "code": code,
        "company": company,
        "market": _norm(c2[0].get_text()),
        "listing_date": listing_date,
        "listing_date_raw": listing_date_raw,
        "approval_date": approval_date,
        "direct_listing": direct_listing,
        "price_range_low": price_range_low,
        "price_range_high": price_range_high,
        "offer_price": offer_price,
        "reference_price": reference_price,
        "public_shares": _kshares(c1[6].get_text()),
        "secondary_shares": secondary_shares,
        "oa_shares": oa_shares,
        "unit": _to_int(c1[7].get_text()),
        "outline_url": outline_url,
    }


def parse_new_listings(html):
    """ページHTML → レコードのリスト(JPX由来フィールドのみ)。構造が違えば JpxParseError。"""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table")
    if table is None or table.find("thead") is None or "上場日" not in table.find("thead").get_text():
        raise JpxParseError("JPXページの構造が想定と違う(上場日の表が見つからない)")
    tbody = table.find("tbody")
    rows = tbody.find_all("tr") if tbody else []
    if not rows or len(rows) % 2 != 0:
        raise JpxParseError("JPXページの構造が想定と違う(行数 {})".format(len(rows)))
    records = []
    for i in range(0, len(rows), 2):
        rec = _parse_pair(rows[i], rows[i + 1])
        if rec is not None:
            records.append(rec)
    if not records:
        raise JpxParseError("JPXページの構造が想定と違う(解析結果0件)")
    return records


def fetch_outline_text(url, timeout=30):
    """会社概要PDFを取得し、全ページのテキストを改行で連結して返す。"""
    from pypdf import PdfReader

    res = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    res.raise_for_status()
    reader = PdfReader(io.BytesIO(res.content))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def parse_outline_text(text):
    """会社概要PDFのテキスト → {listed_shares, industry, business, lead_manager}(取れなければ None)。"""
    t = re.sub(r"[ \t　]+", "", text or "")
    result = {"listed_shares": None, "industry": None, "business": None, "lead_manager": None}

    m = re.search(r"上場時発行済株式総数([\d,]+)株", t)
    if m:
        result["listed_shares"] = int(m.group(1).replace(",", ""))
    # 業種名自体に「・」を含む(情報・通信業)ので、銘柄コード直前の「・」までを取る。値が次の行に来るPDFもある
    m = re.search(r"業種別分類・コード\s*(.+?)・(?=[0-9A-Z]{4})", t)
    if m:
        result["industry"] = m.group(1).strip() or None
    m = re.search(r"幹事取引参加者(.+)", t)
    if m:
        result["lead_manager"] = m.group(1).strip() or None
    m = re.search(r"事業の内容(.+?)業種別分類", t, re.S)
    if m:
        result["business"] = m.group(1).replace("\n", "").replace("\r", "").strip() or None
    return result
