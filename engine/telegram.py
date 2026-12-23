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
SHORT = {"SPX": "S&P", "NIFTY": "Nifty", "UST10Y": "UST10", "S2S10": "2s10s", "DXY": "DXY", "USDINR": "USD/INR",
         "GOLD": "Gold", "BRENT": "Brent", "HYOAS": "HY OAS", "VIX": "VIX"}


def _words(s: str) -> set:
    return {w for w in re.findall(r"[a-z0-9.%$]+", (s or "").lower()) if len(w) > 3}


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rsplit(" ", 1)[0] + "…"


def _crisp_tape(q: dict, weekly: bool) -> str:
    snap = {r["key"]: r for r in q.get("snapshot", [])}
    key = "w1" if weekly else "d1"
    out = []
    for k in CRISP_TAPE:
        r = snap.get(k)
        if not r:
            continue
        v = r.get(key)
        # rate/spread changes are stored in percentage points: x100 = basis points
        chg = "" if v is None else (f" {v * 100:+.0f}bp" if r["is_rate"] else f" {v * 100:+.1f}%")
        out.append(f"{SHORT[k]} {r['last_fmt']}{chg}")
    return " · ".join(out)


def format_crisp(note: dict) -> str:
    """Short Telegram brief (< 2 min read): regime, data prints, 2 takeaways, rates & funding, tape."""
    a, q = note.get("analysis"), note["quant"]
    weekly = note["mode"] == "weekly"
    head = "Weekly" if weekly else "Daily"
    lines = [f"<b>📊 AlphaTerminal · {head}</b> <i>{esc(note['note_label'].split(',')[0])} · to {esc(q['asof'])} close</i>"]
    if a:
        rg = a["regime"]
        lines.append(f"🧭 <b>{esc(_clip(rg['label'], 70))}</b> — {esc(_clip(rg['one_liner'], 170))}")
        prints = [d for d in a.get("data_prints", []) if d.get("event") and d.get("actual")][:5]
        if prints:
            rows = []
            for d in prints:
                vs = []
                if d.get("expected"):
                    vs.append(f"exp {esc(d['expected'])}")
                if d.get("prior"):
                    vs.append(f"prev {esc(d['prior'])}")
                rows.append(f"• <b>{esc(_clip(d['event'], 40))}</b> {esc(d['actual'])}"
                            + (f" ({', '.join(vs)})" if vs else "")
                            + (f" → {esc(_clip(d['read'], 70))}" if d.get("read") else ""))
            lines.append("📈 <b>Data</b>\n" + "\n".join(rows))
        takes = [t for t in a.get("key_takeaways", []) if t][:2] or a.get("bottom_line", [])[:2]
        if takes:
            lines.append("⚡ <b>Takeaways</b>\n" + "\n".join(f"• {esc(_clip(t, 230))}" for t in takes))
        seen = set().union(*[_words(t) for t in takes]) if takes else set()
        seen |= set().union(*[_words(d.get("event", "") + " " + d.get("read", "")) for d in prints]) if prints else set()
        rf = []
        for t in a.get("rates_funding", [])[:2]:
            w = _words(t)
            if w and len(w & seen) / len(w) < 0.5:  # drop near-duplicates of a takeaway/print
                rf.append(t)
                seen |= w
        if rf:
            lines.append("🏦 <b>Rates &amp; funding</b>\n" + "\n".join(f"• {esc(_clip(t, 190))}" for t in rf))
    else:
        sigs = q["signals"][:3]
        lines.append("⚠ <i>AI summary unavailable — top signals:</i>\n" + "\n".join(
            f"• {esc(_clip(s['title'], 110))}" for s in sigs))
    lines.append(f"📉 <b>Tape ({'1w' if weekly else '1d'})</b>\n<code>{esc(_crisp_tape(q, weekly))}</code>")
    if note.get("dashboard_url"):
        lines.append(f'<a href="{esc(note["dashboard_url"])}">Full brief &amp; Rates page →</a>')
    return "\n\n".join(lines)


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
