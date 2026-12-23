"""Telegram delivery (Bot API, HTML parse mode)."""

from __future__ import annotations

import html
import logging
import re
import time

import requests

log = logging.getLogger(__name__)
LIMIT = 4000  # Telegram hard limit is 4096 chars per message

ARROW = {"emerging": "◔", "strengthening": "▲", "fading": "▽", "broken": "✕", "ongoing": "●"}
TAPE = ["SPX", "NIFTY", "UST10Y", "S2S10", "DXY", "USDINR", "GOLD", "BRENT", "HYOAS", "VIX", "BTC"]


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def _tape(q: dict) -> str:
    snap = {r["key"]: r for r in q.get("snapshot", [])}
    parts = []
    for k in TAPE:
        r = snap.get(k)
        if not r:
            continue
        w = r.get("w1")
        if w is None:
            chg = ""
        elif r["is_rate"]:
            chg = f" {w * 100:+.0f}bp"
        else:
            chg = f" {w * 100:+.1f}%"
        parts.append(f"{esc(r['name'])} {esc(r['last_fmt'])}{chg}")
    ra = q.get("regime", {}).get("risk_appetite")
    if ra:
        parts.append(f"Risk appetite {ra['value']}/100")
    return " · ".join(parts)


def format_brief(note: dict) -> str:
    a, q = note.get("analysis"), note["quant"]
    title = "Weekly Macro Review" if note["mode"] == "weekly" else "Morning Macro Brief"
    out = [f"<b>📊 AlphaTerminal · {title}</b>\n<i>{esc(note['note_label'])} · data to {esc(q['asof'])} US close</i>"]
    if a:
        rg = a["regime"]
        out.append(f"<b>Regime: {esc(rg['label'])}</b>\n{esc(rg['one_liner'])}"
                   + (f"\n<i>vs prior:</i> {esc(rg['shift_vs_prior'])}" if rg.get("shift_vs_prior") else ""))
        out.append("<b>Bottom line</b>\n" + "\n".join(f"• {esc(b)}" for b in a["bottom_line"]))
        if a["developments"]:
            items = []
            for i, d in enumerate(a["developments"], 1):
                items.append(f"{i}. <b>{esc(d['headline'])}</b> — {esc(d['what_happened'])}\n"
                             f"   <i>So what:</i> {esc(d['so_what'])}\n"
                             f"   <i>2nd order:</i> {esc(d['second_order'])}")
            out.append("<b>What matters</b>\n" + "\n".join(items))
        if a["trends"]:
            order = {"short": 0, "medium": 1, "long": 2}
            items = [f"{ARROW.get(t['status'], '•')} <b>[{t['horizon'].title()} · {esc(t['status'])}] {esc(t['title'])}</b>\n"
                     f"   {esc(t['evidence'])}\n   → {esc(t['read'])}"
                     for t in sorted(a["trends"], key=lambda t: order.get(t["horizon"], 9))]
            out.append("<b>Trends &amp; regime shifts</b>\n" + "\n".join(items))
        hs = a["hidden_signal"]
        out.append(f"<b>🔍 Under the radar: {esc(hs['title'])}</b>\n{esc(hs['evidence'])}\n"
                   f"<i>Why it's missed:</i> {esc(hs['why_consensus_misses'])}")
        out.append(f"<b>🇮🇳🇦🇪 India / Gulf lens</b>\n{esc(a['india_gulf'])}")
        if a["watch"]:
            out.append("<b>Watch</b>\n" + "\n".join(f"• {esc(w['trigger'])} → {esc(w['implication'])}"
                                                   for w in a["watch"]))
    else:
        out.append("<b>⚠ AI synthesis unavailable today — quant signals only.</b>")
        sigs = note["quant"]["signals"][:10]
        out.append("<b>Top signals</b>\n" + "\n".join(
            f"• [{s['horizon']}] <b>{esc(s['title'])}</b> — {esc(s['detail'])}" for s in sigs))
    out.append(f"<b>Tape (1w)</b>\n<code>{_tape(q)}</code>")
    caveats = list((a or {}).get("data_caveats", [])) + note.get("audit", [])
    if note.get("gaps"):
        caveats.append(f"Missing data: {', '.join(note['gaps'][:8])}" + (" …" if len(note['gaps']) > 8 else ""))
    if caveats:
        out.append("<i>Caveats: " + esc(" · ".join(caveats)) + "</i>")
    if note.get("dashboard_url"):
        out.append(f'<a href="{esc(note["dashboard_url"])}">Open dashboard →</a>')
    return "\n\n".join(out)


CRISP_TAPE = ["SPX", "NIFTY", "UST10Y", "S2S10", "DXY", "USDINR", "GOLD", "BRENT", "HYOAS", "VIX"]
SHORT = {"SPX": "S&P 500", "NIFTY": "Nifty", "UST10Y": "US 10Y", "S2S10": "US 2s10s", "DXY": "Dollar idx",
         "USDINR": "USD/INR", "GOLD": "Gold", "BRENT": "Brent", "HYOAS": "US HY spread", "VIX": "VIX"}
# words that mean the instrument is already quoted in the message body
ALIASES = {"SPX": ("s&p", "spx"), "NIFTY": ("nifty",), "UST10Y": ("10-year", "10y", "10 year", "ten-year"),
           "S2S10": ("2s10s", "2-year", "two-year"), "DXY": ("dollar index", "dxy"), "USDINR": ("rupee", "usd/inr"),
           "GOLD": ("gold",), "BRENT": ("brent", "crude", "oil price", "oil prices"),
           "HYOAS": ("high-yield", "high yield", "junk"), "VIX": ("vix",)}


def _words(s: str) -> set:
    return {w for w in re.findall(r"[a-z0-9.%$]+", (s or "").lower()) if len(w) > 3}


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def _short_date(d: str) -> str:
    try:
        from datetime import date
        x = date.fromisoformat(str(d)[:10])
        return x.strftime("%d %b").lstrip("0")
    except ValueError:
        return ""


def _recent(d: str, since: str | None) -> bool:
    """Keep items dated on/after the window start; undated items are dropped when a window is set."""
    if not since:
        return True
    return bool(d) and str(d)[:10] >= since


def _crisp_tape(q: dict, weekly: bool, body: str) -> str:
    snap = {r["key"]: r for r in q.get("snapshot", [])}
    key = "w1" if weekly else "d1"
    low = body.lower()
    out = []
    for k in CRISP_TAPE:
        r = snap.get(k)
        if not r or any(a in low for a in ALIASES[k]):
            continue  # already quoted above: don't repeat it in the tape
        v = r.get(key)
        # rate/spread changes are stored in percentage points: x100 = basis points
        chg = "" if v is None else (f" {v * 100:+.0f}bp" if r["is_rate"] else f" {v * 100:+.1f}%")
        out.append(f"{SHORT[k]} {r['last_fmt']}{chg}")
    return " · ".join(out)


def _traceable(text: str, corpus: str | None) -> bool:
    """Every material number in `text` must appear in the source news text (guards against
    invented or mis-remembered figures). Small counts and years are ignored."""
    if not corpus:
        return True
    from .analyst import _nums
    pool = {abs(x) for x in _nums(corpus)}
    for x in {abs(v) for v in _nums(text)}:
        if (x < 10 and x == int(x)) or (1900 <= x <= 2100 and x == int(x)):
            continue
        if not any(abs(x - y) <= max(0.011, 0.005 * y) for y in pool):
            return False
    return True


def format_crisp(note: dict) -> str:
    """Short Telegram brief (< 2 min read), always one message:
    theme -> what happened (distinct wire items across regions) -> bottom line ->
    rates & funding (if new) -> other markets not already mentioned."""
    a, q = note.get("analysis"), note["quant"]
    weekly = note["mode"] == "weekly"
    since = note.get("window_start")
    corpus = note.get("_corpus")
    lines = [f"<b>📊 AlphaTerminal · {'Weekly' if weekly else 'Daily'}</b> "
             f"<i>{esc(note['note_label'].split(',')[0])} · data to {esc(q['asof'])} close</i>"]
    body_text = ""
    if a:
        lines.append(f"🧭 <b>{esc(_clip(a['regime']['label'], 90))}</b>")
        body_text += a["regime"]["label"]
        items, seen, per_region = [], set(), {}
        for w in a.get("wire", []):
            fact, why = w.get("fact", ""), w.get("why", "")
            words = _words(fact)
            reg = w.get("region") or "Global"
            if not words or not _recent(w.get("date"), since) or not _traceable(fact, corpus):
                continue
            if seen and len(words & seen) / len(words) >= 0.5:
                continue  # same event as an earlier item
            if per_region.get(reg, 0) >= 2 or len(items) >= 7:
                continue
            per_region[reg] = per_region.get(reg, 0) + 1
            seen |= words
            dt = _short_date(w.get("date"))
            items.append(f"• <b>{esc(reg)}:</b> {esc(_clip(fact, 220))}"
                         + (f" <i>— {esc(_clip(why, 110))}</i>" if why else "")
                         + (f" ({dt})" if dt else ""))
            body_text += " " + fact + " " + why
        if items:
            lines.append("🌍 <b>What happened</b>\n" + "\n".join(items))
        bl = a.get("bottom_line_short") or (a.get("bottom_line") or [""])[0]
        if bl and _traceable(bl, corpus + "\n" + body_text if corpus else None):
            lines.append(f"⚡ <b>Bottom line:</b> {esc(_clip(bl, 230))}")
            body_text += " " + bl
        rf = []
        for item in a.get("rates_funding", [])[:2]:
            t = item.get("text", "") if isinstance(item, dict) else str(item)
            d = item.get("date", "") if isinstance(item, dict) else ""
            w = _words(t)
            if not w or not _recent(d, since) or not _traceable(t, corpus) or len(w & seen) / len(w) >= 0.5:
                continue
            dt = _short_date(d)
            rf.append(f"• {esc(_clip(t, 200))}{' (' + dt + ')' if dt else ''}")
            seen |= w
            body_text += " " + t
        if rf:
            lines.append("🏦 <b>Rates &amp; funding</b>\n" + "\n".join(rf))
    if not a or len(lines) <= 2:
        sigs = q["signals"][:3]
        lines.append("⚠ <i>News summary unavailable today. Top market signals:</i>\n" + "\n".join(
            f"• {esc(_clip(s['title'], 120))}" for s in sigs))
        body_text += " " + " ".join(s["title"] for s in sigs)
    tape = _crisp_tape(q, weekly, body_text)
    if tape:
        lines.append(f"📉 <b>Other markets ({'1w' if weekly else '1d'})</b>\n<code>{esc(tape)}</code>")
    if note.get("dashboard_url"):
        lines.append(f'<a href="{esc(note["dashboard_url"])}">Full brief &amp; Rates page →</a>')
    text = "\n\n".join(lines)
    if len(text) > LIMIT:  # keep it one message
        text = "\n\n".join(l for l in lines if "Other markets" not in l)[:LIMIT]
    return text


def split(text: str, limit: int = LIMIT) -> list[str]:
    """Split on section boundaries, then lines, so HTML tags are never cut."""
    chunks, cur = [], ""
    for block in text.split("\n\n"):
        piece = block if not cur else "\n\n" + block
        if len(cur) + len(piece) <= limit:
            cur += piece
            continue
        if cur:
            chunks.append(cur)
            cur = ""
        if len(block) <= limit:
            cur = block
        else:
            for line in block.split("\n"):
                add = line if not cur else "\n" + line
                if len(cur) + len(add) > limit:
                    chunks.append(cur)
                    cur = line[:limit]
                else:
                    cur += add
    if cur:
        chunks.append(cur)
    return chunks


def send(token: str, chat_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chunk in split(text):
        for attempt in range(3):
            r = requests.post(url, json={"chat_id": chat_id, "text": chunk, "parse_mode": "HTML",
                                         "disable_web_page_preview": True}, timeout=30)
            if r.ok:
                break
            if r.status_code == 429:
                time.sleep(int(r.json().get("parameters", {}).get("retry_after", 5)))
                continue
            if r.status_code == 400 and "parse" in r.text.lower():
                # Malformed HTML should never block delivery: resend as plain text
                plain = html.unescape(re.sub(r"<[^>]+>", "", chunk))
                r = requests.post(url, json={"chat_id": chat_id, "text": plain}, timeout=30)
                if r.ok:
                    break
            log.error("Telegram send failed (%s): %s", r.status_code, r.text[:300])
            if attempt == 2:
                r.raise_for_status()
            time.sleep(2 ** attempt)
        time.sleep(1)
