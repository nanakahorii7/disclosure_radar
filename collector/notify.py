# -*- coding: utf-8 -*-
"""通知ルール(config/rules.yml)の評価とDiscord Webhookへの送信。"""
import os
import time

import requests
import yaml

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RULES_PATH = os.path.join(_ROOT, "config", "rules.yml")

MAX_EMBEDS = 10  # Discordの1メッセージ上限

_CATEGORY_LABEL = {
    "large_holding": ("\U0001F40B", "大量保有報告書", 0x1E88E5),   # 🐋 青
    "change_report": ("\U0001F504", "変更報告書", 0xFB8C00),       # 🔄 橙
    "buyback": ("\U0001F4B0", "自社株買い", 0x43A047),             # 💰 緑
    "tob": ("\U0001F4E3", "TOB", 0xE53935),                        # 📣 赤
    "news": ("\U0001F4F0", "ニュース", 0x757575),                  # 📰 灰
    "ir_pts": ("\U0001F680", "引け後IR×PTS上昇", 0xFF6D00),        # 🚀 橙
}


def load_rules(path=RULES_PATH):
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    return config.get("rules") or []


def find_matching_rule(item, rules):
    """アイテムに最初にマッチしたルールを返す。どれにもマッチしなければNone。"""
    for rule in rules:
        if _match_one(item, rule.get("match") or {}):
            return rule
    return None


def _match_one(item, cond):
    categories = cond.get("category")
    if categories and item.get("category") not in categories:
        return False
    title = item.get("title") or ""
    contains = cond.get("title_contains")
    if contains and not any(word in title for word in contains):
        return False
    not_contains = cond.get("title_not_contains")
    if not_contains and any(word in title for word in not_contains):
        return False
    # 数値条件: 保有割合が取れていない書類(None)は不成立=通知しない(フェイルセーフ)
    if "prev_ratio_min" in cond:
        prev = item.get("prev_ratio")
        if prev is None or prev < cond["prev_ratio_min"]:
            return False
    if "ratio_below" in cond:
        ratio = item.get("ratio")
        if ratio is None or ratio >= cond["ratio_below"]:
            return False
    return True


def send_discord(matched, webhook_url):
    """(アイテム, マッチしたルール)のリストをDiscordに通知する。上限超過分は件数だけ知らせる。"""
    if not matched:
        return 0
    if not webhook_url:
        print("[warn] DISCORD_WEBHOOK_URL未設定のため通知をスキップ({}件)".format(len(matched)))
        return 0

    embeds = [_to_embed(item, rule) for item, rule in matched[:MAX_EMBEDS]]
    payload = {"embeds": embeds}
    rest = len(matched) - MAX_EMBEDS
    if rest > 0:
        payload["content"] = "ほか{}件の新着があります(タイムラインで確認)".format(rest)

    res = requests.post(webhook_url, json=payload, timeout=30)
    if res.status_code not in (200, 204):
        raise RuntimeError("Discord通知に失敗: HTTP {} {}".format(res.status_code, res.text[:200]))
    time.sleep(1)  # 連続実行時のレート制限対策
    return len(matched)


def _to_embed(item, rule=None):
    emoji, label, color = _CATEGORY_LABEL.get(item.get("category"), ("\U0001F4C4", "開示", 0x757575))
    if rule:
        emoji = rule.get("emoji", emoji)
        label = rule.get("label", label)
        color = rule.get("color", color)
    company = item.get("company")
    code = item.get("code")
    if company and code:
        subject = "[{}] {}".format(code, company)
    else:
        subject = company or "銘柄不明"

    lines = ["**{}**".format(subject)]
    if item.get("filer"):
        lines.append("提出者: {}".format(item["filer"]))
    ratio = item.get("ratio")
    if ratio is not None:
        prev = item.get("prev_ratio")
        if prev is not None:
            lines.append("保有割合: {:.2f}% (前回 {:.2f}%)".format(ratio, prev))
        else:
            lines.append("保有割合: {:.2f}% (新規)".format(ratio))
    published = item.get("published_at") or ""
    if published:
        lines.append("提出時刻: {}".format(published[11:16] or published))

    title = "{} {} | {}".format(emoji, label, item.get("title") or "")
    return {
        "title": title[:250],
        "url": item.get("url"),
        "description": "\n".join(lines)[:2000],
        "color": color,
    }


def _format_price(value):
    """株価の表示。PTSは209.6のような小数もあるので、整数なら小数点を出さない。"""
    if value is None:
        return "-"
    if float(value) == int(value):
        return "{:,}".format(int(value))
    return "{:,.1f}".format(value)


def _to_pts_embed(alert, max_ir=3):
    """引け後IR×PTS上昇のアラートをDiscordのembedにする。"""
    emoji, label, color = _CATEGORY_LABEL["ir_pts"]
    pts = alert.get("pts") or {}
    company = alert.get("company") or (pts.get("name") or "銘柄不明")
    code = alert.get("code") or "----"

    lines = [
        "PTS {}円 (**{:+.2f}%** / 東証終値 {}円)".format(
            _format_price(pts.get("pts_price")), pts.get("rate") or 0.0,
            _format_price(pts.get("close"))),
        "売買代金 {:,}万円 ・ 出来高 {:,}株".format(
            int((pts.get("turnover") or 0) / 10000), pts.get("volume") or 0),
    ]
    irs = alert.get("irs") or []
    for ir in irs[:max_ir]:
        published = ir.get("published_at") or ""
        lines.append("{} {}".format(published[11:16] or "--:--", ir.get("title") or ""))
    rest = len(irs) - max_ir
    if rest > 0:
        lines.append("…ほか{}件の開示".format(rest))

    return {
        "title": "{} {} | [{}] {}".format(emoji, label, code, company)[:250],
        "url": alert.get("url"),
        "description": "\n".join(lines)[:2000],
        "color": color,
    }


def send_pts_alerts(alerts, webhook_url, max_embeds=MAX_EMBEDS, max_ir=3):
    """PTSアラートをDiscordに送る。送信できた件数を返す。

    既存の send_discord とは別関数にしてある(大量保有通知の表示を変えないため)。
    """
    if not alerts:
        return 0
    if not webhook_url:
        print("[warn] Discord Webhook URL未設定のため通知をスキップ({}件)".format(len(alerts)))
        return 0

    embeds = [_to_pts_embed(a, max_ir) for a in alerts[:max_embeds]]
    payload = {"embeds": embeds}
    rest = len(alerts) - max_embeds
    if rest > 0:
        payload["content"] = "ほか{}件の該当銘柄があります".format(rest)

    res = requests.post(webhook_url, json=payload, timeout=30)
    if res.status_code not in (200, 204):
        raise RuntimeError("Discord通知に失敗: HTTP {} {}".format(res.status_code, res.text[:200]))
    time.sleep(1)  # 連続実行時のレート制限対策
    return len(alerts)


# ---- 好材料IR通知(設計書_好材料IR通知.md §5.6) ----

_IR_LABEL = {
    "earnings_revision": ("\U0001F4C8", "業績上方修正"),      # 📈
    "dividend": ("\U0001F4B4", "増配・配当"),                 # 💴
    "order_contract": ("\U0001F4DD", "受注・契約"),           # 📝
    "alliance": ("\U0001F91D", "提携"),                       # 🤝
    "buyback": ("\U0001F4B0", "自社株買い"),                  # 💰
    "shareholder_benefit": ("\U0001F381", "株主優待"),        # 🎁
    "stock_split": ("✂️", "株式分割"),              # ✂️
    "tob": ("\U0001F4E3", "TOB"),                             # 📣
    "approval": ("✅", "承認・採択"),                     # ✅
    "other": ("\U0001F7E2", "好材料"),                        # 🟢
}
_IR_STARS = {3: "★★★", 2: "★★☆", 1: "★☆☆"}
_IR_COLOR = {3: 0x2E7D32, 2: 0x66BB6A, 1: 0x66BB6A}


class IrSendError(Exception):
    """Discord送信の失敗。sent_ids に失敗前に送れたレコードのidを持つ。"""

    def __init__(self, sent_ids, message):
        Exception.__init__(self, message)
        self.sent_ids = sent_ids


def _format_amount(value):
    """1000 → "1,000"、-133 → "△133"、12.5 → "12.5"。"""
    if value is None:
        return "-"
    v = float(value)
    sign = "△" if v < 0 else ""
    v = abs(v)
    if v == int(v):
        return "{}{:,}".format(sign, int(v))
    return "{}{:,.1f}".format(sign, v)


def _revision_line(rev):
    b = float(rev["before"])
    a = float(rev["after"])
    if b > 0:
        change = "{:+.1%}".format((a - b) / b)
    elif a > 0:
        change = "黒字転換"
    elif b < 0 and a < 0:
        change = "赤字縮小" if a > b else "赤字拡大"
    else:
        change = "-"
    return "**{} {}→{}{}({})**".format(
        rev.get("metric") or "", _format_amount(b), _format_amount(a), rev.get("unit") or "", change)


def _to_ir_embed(record):
    emoji, label = _IR_LABEL.get(record.get("category"), _IR_LABEL["other"])
    strength = record.get("strength") or 1
    lines = []
    if record.get("revision"):
        lines.append(_revision_line(record["revision"]))
    if record.get("summary"):
        lines.append(record["summary"])
    for num in record.get("key_numbers") or []:
        lines.append("・" + num)
    pub = record.get("published_at") or ""
    lines.append("公表 {}/{} {} ・ {}".format(pub[5:7], pub[8:10], pub[11:16], record.get("title") or ""))
    return {
        "title": "{} {} {} | [{}] {}".format(
            emoji, label, _IR_STARS.get(strength, ""), record.get("code"), record.get("company"))[:250],
        "url": record.get("url"),
        "description": "\n".join(lines)[:2000],
        "color": _IR_COLOR.get(strength, 0x66BB6A),
        "footer": {"text": "判定: {} ・ 参考情報(売買推奨ではありません)".format(record.get("model") or "-")},
    }


def _post_with_retry(webhook_url, payload):
    res = requests.post(webhook_url, json=payload, timeout=30)
    if res.status_code == 429:
        try:
            wait = float(res.json().get("retry_after", 1))
        except ValueError:
            wait = 1.0
        time.sleep(wait)
        res = requests.post(webhook_url, json=payload, timeout=30)
    return res


def send_ir_alerts(records, webhook_url, max_alerts=50):
    """通知対象レコード(並べ替え・件数制限は呼び出し側で済ませておく必要はない)をDiscordに送る。

    strength 降順・published_at 昇順に並べ、先頭 max_alerts 件を10件ずつ送る。
    送れたレコードの id のリストを返す。失敗したら送れた分の id を持った IrSendError を投げる。
    """
    if not records:
        return []
    ordered = sorted(records, key=lambda r: r.get("published_at") or "")
    ordered = sorted(ordered, key=lambda r: -(r.get("strength") or 0))
    targets = ordered[:max_alerts]
    overflow = len(ordered) - len(targets)

    sent_ids = []
    chunks = [targets[i:i + MAX_EMBEDS] for i in range(0, len(targets), MAX_EMBEDS)]
    for idx, chunk in enumerate(chunks):
        payload = {"embeds": [_to_ir_embed(r) for r in chunk]}
        if overflow > 0 and idx == len(chunks) - 1:
            payload["content"] = "ほか{}件の好材料IRは件数上限のため省略しました".format(overflow)
        if idx > 0:
            time.sleep(1)
        res = _post_with_retry(webhook_url, payload)
        if res.status_code not in (200, 204):
            raise IrSendError(sent_ids, "Discord送信失敗 HTTP {}".format(res.status_code))
        sent_ids.extend(r["id"] for r in chunk)
    return sent_ids
