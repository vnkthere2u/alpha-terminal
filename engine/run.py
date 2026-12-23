"""Entry point.

    python -m engine.run                 # auto mode (Sunday Dubai = weekly, else daily)
    python -m engine.run --mode weekly
    python -m engine.run --no-llm        # quant-only (no Gemini calls)
    python -m engine.run --no-telegram --print
    python -m engine.run --synthetic     # offline smoke test with synthetic data

Environment: FRED_API_KEY, GEMINI_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID,
optional GEMINI_MODEL, DASHBOARD_URL.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback
from datetime import timedelta

from . import config, signals, store, telegram
from . import news as newsfeed
from .analyst import Analyst, audit_numbers, build_digest, dubai_now, prior_summary

log = logging.getLogger("alpha")


def dashboard_url() -> str:
    if os.getenv("DASHBOARD_URL"):
        return os.environ["DASHBOARD_URL"]
    repo = os.getenv("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner.lower()}.github.io/{name}/"
    return ""


# A day's edition only counts once it is built after the prior US session has closed
# (US close is 01:00 Dubai in winter, 00:00 in summer; data settles shortly after).
EDITION_VALID_FROM_HOUR = 5
MORNING_START, MORNING_END = 5, 12


def edition_is_current(now) -> bool:
    """True if today's edition exists and was generated after the US close."""
    f = store.HIST / f"{now.strftime('%Y-%m-%d')}.json"
    if not f.exists():
        return False
    try:
        import json
        from datetime import datetime
        gen = datetime.fromisoformat(json.loads(f.read_text()).get("generated_at", ""))
        return gen.hour >= EDITION_VALID_FROM_HOUR
    except Exception:
        return True  # unreadable timestamp: do not risk a duplicate brief


def window_start(mode: str, now) -> str:
    """Earliest date a news item may carry to count as 'latest' (Dubai calendar)."""
    days = 7 if mode == "weekly" else (3 if now.weekday() == 0 else 1)
    return (now - timedelta(days=days)).strftime("%Y-%m-%d")


def rates_funding_items(mode: str, now) -> str:
    """UAE/GCC issuance, rating and CBUAE headlines plus newly logged deals, for the short brief."""
    lines = []
    try:
        from .rates import fetch_headlines
        days = 7 if mode == "weekly" else (3 if now.weekday() == 0 else 2)
        keep = ("bond", "sukuk", "issu", "rating", "upgrade", "downgrade", "outlook", "eibor", "central bank",
                "cbuae", "prices", "priced", "tranche", "debt sale")
        for h in fetch_headlines(days=days, per_topic=4):
            t = h["title"]
            if any(k in t.lower() for k in keep) and h["topic"] not in ("Federal Reserve rate decision", "Treasury yields auction", "SOFR swap rates"):
                lines.append(f"[{(h.get('date') or '')[:10]}] {t}")
    except Exception as e:
        log.warning("rates headlines unavailable: %s", e)
    try:
        import json
        iss = json.loads((store.DATA / "issuance.json").read_text())
        cutoff = window_start(mode, now)
        for d in iss.get("deals", []):
            if d.get("pricing_date", "") >= cutoff and d.get("check") != "inconsistent":
                lvl = f"UST+{round(d['spread_bp_ust'])}bp" if d.get("spread_bp_ust") is not None else (
                    f"{d['reoffer_yield_pct']}%" if d.get("reoffer_yield_pct") else "terms only")
                size = f" {d['currency']} {d['size_mn']:,.0f}mn" if d.get("size_mn") else ""
                lines.append(f"[{d['pricing_date']}] DEAL LOG: {d['issuer']}{size} {d['tenor_years']}y {d.get('instrument', 'bond')} at {lvl} ({d.get('rating') or 'n/r'})")
    except Exception:
        pass
    return "\n".join(lines[:25])


def news_since(mode: str, now) -> str:
    if mode == "weekly":
        start = now - timedelta(days=7)
    elif now.weekday() == 0:  # Monday: cover Friday session + weekend
        start = now - timedelta(days=3)
    else:
        start = now - timedelta(days=1)
    return start.strftime("%a %d %b %Y %H:%M") + " Dubai time"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["auto", "daily", "weekly"], default="auto")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--no-telegram", action="store_true")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--print", action="store_true", help="print the Telegram text to stdout")
    ap.add_argument("--synthetic", action="store_true", help="offline synthetic data (testing)")
    ap.add_argument("--skip-if-done", action="store_true",
                    help="exit quietly if today's edition already exists (backup schedule slots)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    now = dubai_now()
    mode = args.mode if args.mode != "auto" else ("weekly" if now.weekday() == 6 else "daily")
    if args.skip_if_done and edition_is_current(now):
        log.info("edition for %s already published; backup slot exiting", now.strftime("%Y-%m-%d"))
        return 0
    if os.getenv("GITHUB_EVENT_NAME") == "schedule" and not (MORNING_START <= now.hour < MORNING_END):
        # GitHub sometimes fires cron runs many hours late; a brief at midnight would use
        # yesterday's data and block the proper morning edition.
        log.info("schedule run outside the %02d:00-%02d:00 Dubai window (now %s); exiting",
                 MORNING_START, MORNING_END, now.strftime("%H:%M"))
        return 0
    tg_token, tg_chat = os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", "")
    send_tg = not args.no_telegram and tg_token and tg_chat

    try:
        prev = store.load_previous()
        if args.synthetic:
            sys.path.insert(0, str(store.ROOT))
            from tests.synthetic import make
            panel, cot, _ = make()
            gaps: list[str] = ["synthetic-data"]
        else:
            from .data import load_all
            md = load_all(os.getenv("FRED_API_KEY", ""))
            panel, cot, gaps = md.prices, md.cot, md.gaps
        log.info("panel %s, asof %s, gaps %d", panel.shape, panel.index.max().date(), len(gaps))

        prev_signals = prev["quant"]["signals"] if prev and prev.get("quant") else None
        # Only treat a signal as "ongoing" if the previous run used an earlier data date
        if prev and prev.get("quant", {}).get("asof") == str(panel.index.max().date()):
            prev_signals = prev.get("prev_signals_ref") or prev_signals
        q = signals.run_all(panel, cot, previous=prev_signals)
        log.info("%d signals", len(q["signals"]))

        note = {
            "mode": mode,
            "note_date": now.strftime("%Y-%m-%d"),
            "note_label": now.strftime("%a %d %b %Y, %H:%M GST"),
            "generated_at": now.isoformat(),
            "trigger": os.getenv("GITHUB_EVENT_NAME", "local"),  # schedule / workflow_dispatch / push
            "dashboard_url": dashboard_url(),
            "gaps": gaps,
            "quant": q,
            "analysis": None,
            "news": "",
            "audit": [],
            "llm": None,
            "prev_signals_ref": prev_signals,
        }

        if not args.no_llm and os.getenv("GEMINI_API_KEY"):
            digest = build_digest(q, gaps)
            an = Analyst()
            try:
                days = (config.NEWS_DAYS_WEEKLY if mode == "weekly"
                        else config.NEWS_DAYS_DAILY + (2 if now.weekday() == 0 else 0))
                heads = newsfeed.as_text(newsfeed.headlines(days=days))
                log.info("headlines collected: %d", len(heads.splitlines()))
                titles = [s["title"] for s in q["signals"][:8]]
                news = an.news(now.strftime("%a %d %b %Y"), news_since(mode, now), titles, heads)
                note["news"] = news
                note["_corpus"] = news + "\n" + heads
            except Exception as e:
                log.error("news scan failed: %s", e)
                news = "News scan unavailable today."
                note["gaps"].append("news-scan")
            prior, prior_date = prior_summary(prev)
            rates_items = rates_funding_items(mode, now)
            note["rates_items"] = rates_items
            note["_corpus"] = note.get("_corpus", "") + "\n" + rates_items
            note["window_start"] = window_start(mode, now)
            try:
                analysis = an.synthesise(mode, now.strftime("%a %d %b %Y"), q["asof"], digest, news,
                                         prior, prior_date, rates_items, note["window_start"])
                note["analysis"] = analysis
                unverified = audit_numbers(analysis, digest + "\n" + news + "\n" + prior + "\n" + rates_items)
                if unverified:
                    note["audit"] = [f"{len(unverified)} figure(s) not traceable to source data: "
                                     + ", ".join(unverified[:10])]
            except Exception as e:
                log.error("synthesis failed: %s", e)
                note["gaps"].append("ai-synthesis")
            note["llm"] = {"model": an.model, **an.usage, "grounded": an.grounded,
                           "est_cost_usd": an.cost_usd(), "errors": an.errors_seen[-6:]}
            log.info("LLM usage %s", note["llm"])
        elif not args.no_llm:
            note["gaps"].append("no-gemini-key")

        fmt = os.getenv("TELEGRAM_FORMAT", "crisp").lower()
        text = telegram.format_crisp(note) if fmt == "crisp" else telegram.format_brief(note)
        if args.print:
            print(text)
        note.pop("_corpus", None)  # source text for the Telegram number check; not stored
        if not args.no_save:
            store.save(note)
        if send_tg:
            telegram.send(tg_token, tg_chat, text)
            log.info("Telegram sent")
        return 0
    except Exception as e:
        log.error("run failed: %s\n%s", e, traceback.format_exc())
        if send_tg:
            try:
                telegram.send(tg_token, tg_chat, f"⚠ AlphaTerminal run failed: {telegram.esc(e)}")
            except Exception:
                pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
