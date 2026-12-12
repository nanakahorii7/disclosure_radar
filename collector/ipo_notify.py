# -*- coding: utf-8 -*-
"""IPO上場予定の派生指標とDiscord通知の文面・送信(設計書: docs/設計書_IPO通知.md §5.4・§5.5)。"""
import time

from collector import notify

KABUTAN_URL = "https://kabutan.jp/stock/?code={}"
_WEEKDAYS = u"月火水木金土日"
_TIER_COLOR = {u"軽量": 0xE53935, u"中型": 0xFB8C00, u"大型": 0x1E88E5}
_NO_TIER_COLOR = 0x757575
_FOOTER = u"JPX新規上場会社情報より ・ 参考情報(売買推奨ではありません)"
_MAX_CONTENT = 2000


def metrics(rec, cfg):
    total = (rec.get("public_shares") or 0) + (rec.get("secondary_shares") or 0) + (rec.get("oa_shares") or 0)
    price = rec.get("offer_price")
    listed = rec.get("listed_shares")
    absorb = price * total if price and total > 0 else None
    mcap = price * listed if price and listed else None
    sell_ratio = None
    if total > 0:
        sell_ratio = float((rec.get("secondary_shares") or 0) + (rec.get("oa_shares") or 0)) / total
    high = rec.get("price_range_high")
    low = rec.get("price_range_low")
    upper = price is not None and high is not None and price == high
    lower = (not upper) and price is not None and low is not None and price == low
    if absorb is None:
        tier = None
    elif absorb < cfg.get("tier_light_below_oku", 10) * 1e8:
        tier = u"軽量"
    elif absorb >= cfg.get("tier_large_from_oku", 50) * 1e8:
        tier = u"大型"
    else:
        tier = u"中型"
    return {"total": total, "absorb": absorb, "mcap": mcap, "sell_ratio": sell_ratio,
            "upper": upper, "lower": lower, "tier": tier}


# ---- 書式 ----

def fmt_oku(yen):
    return u"{:,.1f}億円".format(yen / 1e8)


def fmt_kshares(shares):
    s = u"{:,.1f}".format(shares / 1000.0)
    return s[:-2] if s.endswith(".0") else s


def fmt_yen(v):
    return u"{:,}円".format(int(v))


def fmt_pct(x):
    return u"{:.1f}%".format(x * 100)


def fmt_day(d):
    return u"{}/{}({})".format(d.month, d.day, _WEEKDAYS[d.weekday()])


def sort_records(recs, cfg):
    def key(r):
        a = metrics(r, cfg)["absorb"]
        return (a is None, a or 0, r.get("code") or "")
    return sorted(recs, key=key)


# ---- 前日通知 ----

def _price_line(rec, m):
    if rec.get("direct_listing"):
        ref = rec.get("reference_price")
        return u"直接上場(公募・売出なし)・流通参考値段 {}".format(fmt_yen(ref) if ref is not None else "-")
    low, high = rec.get("price_range_low"), rec.get("price_range_high")
    range_text = None
    if low is not None and high is not None:
        range_text = u"仮条件 {:,}〜{:,}円".format(low, high)
    price = rec.get("offer_price")
    if price is None:
        return u"公開価格 未定({})".format(range_text) if range_text else u"公開価格 未定"
    line = u"公開価格 **{}**".format(fmt_yen(price))
    if range_text:
        if m["upper"]:
            range_text += u"・**上限で決定**"
        elif m["lower"]:
            range_text += u"・**下限で決定**"
        line += u"({})".format(range_text)
    return line


def _size_line(m):
    if m["absorb"] is None:
        return u"想定時価総額 -"
    mcap = u"**{}**".format(fmt_oku(m["mcap"])) if m["mcap"] is not None else "-"
    return u"想定時価総額 {} ・ 吸収金額 **{}**({})".format(mcap, fmt_oku(m["absorb"]), m["tier"])


def _shares_line(rec, m):
    ratio = fmt_pct(m["sell_ratio"]) if m["sell_ratio"] is not None else "-"
    return u"公募 {}千株 / 売出 {}千株 / OA {}千株(売出比率 {})".format(
        fmt_kshares(rec.get("public_shares") or 0), fmt_kshares(rec.get("secondary_shares") or 0),
        fmt_kshares(rec.get("oa_shares") or 0), ratio)


def to_preview_embed(rec, cfg):
    m = metrics(rec, cfg)
    lines = [_price_line(rec, m), _size_line(m)]
    if not rec.get("direct_listing"):
        lines.append(_shares_line(rec, m))
    industry, lead = rec.get("industry"), rec.get("lead_manager")
    if industry or lead:
        lines.append(u"業種 {} ・ 主幹事 {}".format(industry or "-", lead or "-"))
    business = rec.get("business")
    if business:
        limit = cfg.get("business_max_chars", 60)
        if len(business) > limit:
            business = business[:limit] + u"…"
        lines.append(u"事業 " + business)
    if rec.get("outline_url"):
        lines.append(u"[会社概要PDF]({})".format(rec["outline_url"]))
    return {
        "title": u"\U0001F195 [{}] {} | {}".format(rec["code"], rec.get("company") or "", rec.get("market") or "")[:250],
        "url": KABUTAN_URL.format(rec["code"]),
        "description": u"\n".join(lines)[:2000],
        "color": _TIER_COLOR.get(m["tier"], _NO_TIER_COLOR),
        "footer": {"text": _FOOTER},
    }


def build_preview_payloads(day, recs, today, cfg, test=False):
    """前日通知の payload のリスト。day は上場日、today は送信日(JSTの日付)。"""
    ordered = sort_records(recs, cfg)
    when = u"明日" if (day - today).days == 1 else u"次の営業日"
    header = u"\U0001F4C5 **{} {} 上場 {}社**".format(when, fmt_day(day), len(ordered))
    if test:
        header = u"【テスト】" + header
    payloads = []
    for i in range(0, len(ordered), notify.MAX_EMBEDS):
        payload = {"embeds": [to_preview_embed(r, cfg) for r in ordered[i:i + notify.MAX_EMBEDS]]}
        if i == 0:
            payload["content"] = header
        payloads.append(payload)
    return payloads


# ---- 当日朝通知 ----

def morning_line(rec, cfg):
    m = metrics(rec, cfg)
    if rec.get("direct_listing"):
        ref = rec.get("reference_price")
        price_part = u"直接上場 参考値段{}".format(fmt_yen(ref) if ref is not None else "-")
    else:
        price = rec.get("offer_price")
        absorb = u"{}({})".format(fmt_oku(m["absorb"])[:-1], m["tier"]) if m["absorb"] is not None else "-"
        price_part = u"公開価格{} 吸収{}".format(fmt_yen(price) if price is not None else "-", absorb)
    mcap = fmt_oku(m["mcap"])[:-1] if m["mcap"] is not None else "-"
    return u"・[{}] {} {} {} 時価総額{} <{}>".format(
        rec["code"], rec.get("company") or "", rec.get("market") or "", price_part, mcap,
        KABUTAN_URL.format(rec["code"]))


def build_morning_payloads(day, recs, cfg, test=False):
    ordered = sort_records(recs, cfg)
    header = u"\U0001F514 **本日 {} 上場 {}社**(初値決定までは成行注文不可)".format(fmt_day(day), len(ordered))
    if test:
        header = u"【テスト】" + header
    payloads = []
    current = header
    for rec in ordered:
        line = morning_line(rec, cfg)
        if len(current) + 1 + len(line) > _MAX_CONTENT:
            payloads.append({"content": current})
            current = line
        else:
            current += u"\n" + line
    payloads.append({"content": current})
    return payloads


def send_payloads(payloads, webhook_url):
    for idx, payload in enumerate(payloads):
        if idx > 0:
            time.sleep(1)
        res = notify._post_with_retry(webhook_url, payload)
        if res.status_code not in (200, 204):
            raise RuntimeError("Discord送信失敗 HTTP {}: {}".format(res.status_code, res.text[:200]))
