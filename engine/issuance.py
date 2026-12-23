"""UAE primary-market deal log: where UAE issuers have priced bonds/sukuk, by tenor and rating.

There is no free structured feed for GCC new-issue pricing, so the log is built from
public reporting and grows daily:
  * backfill: Gemini + Google Search, a few issuers per run, back to BACKFILL_START
  * daily:    Google News headlines on UAE pricings + a short Gemini search sweep
Every deal is checked against the US Treasury curve on its pricing date (FRED history):
re-offer yield minus the interpolated UST must agree with the reported spread. Deals that
fail are kept but flagged, and are excluded from the fitted comparables curve.

Output: docs/data/issuance.json  {deals: [...], progress: {...}, fits: {...}}
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from datetime import date, datetime, timedelta

import pandas as pd

from . import curves as C
from .store import DATA, _clean

log = logging.getLogger("issuance")
OUT = DATA / "issuance.json"
BACKFILL_START = "2024-01-01"
BATCH = 3            # issuers per backfill search
BATCHES_PER_RUN = 3  # backfill searches per daily run (free-tier friendly)

# Indicative rating buckets and sectors (verify current ratings; used when a deal omits them)
ISSUERS = [
    ("Emirate of Abu Dhabi", "Sovereign", "Abu Dhabi", "AA"),
    ("UAE Federal Government", "Sovereign", "Federal", "AA"),
    ("Government of Sharjah", "Sovereign", "Sharjah", "BBB-"),
    ("Government of Dubai", "Sovereign", "Dubai", "A-"),
    ("ADNOC", "Energy", "Abu Dhabi", "AA"),
    ("ADNOC Murban", "Energy", "Abu Dhabi", "AA"),
    ("Mubadala", "Sovereign wealth", "Abu Dhabi", "AA"),
    ("ADQ", "Sovereign wealth", "Abu Dhabi", "AA"),
    ("TAQA", "Utilities", "Abu Dhabi", "AA-"),
    ("Masdar", "Utilities", "Abu Dhabi", "AA-"),
    ("First Abu Dhabi Bank", "Bank", "Abu Dhabi", "AA-"),
    ("Abu Dhabi Commercial Bank", "Bank", "Abu Dhabi", "A"),
    ("Abu Dhabi Islamic Bank", "Bank", "Abu Dhabi", "A"),
    ("Emirates NBD", "Bank", "Dubai", "A+"),
    ("Dubai Islamic Bank", "Bank", "Dubai", "A"),
    ("Mashreq", "Bank", "Dubai", "A-"),
    ("DP World", "Transport", "Dubai", "BBB+"),
    ("DEWA", "Utilities", "Dubai", "BBB+"),
    ("Emirates Airline", "Transport", "Dubai", "BBB"),
    ("Emaar", "Real estate", "Dubai", "BBB"),
    ("Aldar", "Real estate", "Abu Dhabi", "BBB+"),
    ("e& (Emirates Telecommunications)", "Telecom", "Abu Dhabi", "AA-"),
    ("Abu Dhabi Developmental Holding", "Sovereign wealth", "Abu Dhabi", "AA"),
    ("Abu Dhabi Ports (AD Ports)", "Transport", "Abu Dhabi", "A"),
]
ISSUER_META = {n: {"sector": s, "emirate": e, "bucket": b} for n, s, e, b in ISSUERS}
RATING_SCALE = ["AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-", "BB+", "BB", "BB-"]
MOODY_MAP = {"Aaa": "AAA", "Aa1": "AA+", "Aa2": "AA", "Aa3": "AA-", "A1": "A+", "A2": "A", "A3": "A-",
             "Baa1": "BBB+", "Baa2": "BBB", "Baa3": "BBB-", "Ba1": "BB+", "Ba2": "BB", "Ba3": "BB-"}

DEAL_SCHEMA = {"type": "object", "properties": {"deals": {"type": "array", "items": {"type": "object", "properties": {
    "issuer": {"type": "string"}, "pricing_date": {"type": "string"}, "currency": {"type": "string"},
    "instrument": {"type": "string"}, "size_mn": {"type": "number"}, "tenor_years": {"type": "number"},
    "coupon_pct": {"type": "number"}, "reoffer_yield_pct": {"type": "number"},
    "spread_bp": {"type": "number"}, "spread_benchmark": {"type": "string"},
    "rating": {"type": "string"}, "orderbook_mn": {"type": "number"}, "source": {"type": "string"},
    "source_url": {"type": "string"}},
    "required": ["issuer", "pricing_date", "currency", "tenor_years", "source"]}}},
    "required": ["deals"]}


def norm_rating(r: str | None) -> str | None:
    if not r:
        return None
    for tok in re.split(r"[/,;\s]+", str(r)):
        tok = tok.strip().rstrip("*")
        if tok in RATING_SCALE:
            return tok
        if tok in MOODY_MAP:
            return MOODY_MAP[tok]
    return None


def canon_issuer(name: str) -> str:
    n = (name or "").lower()
    for k in ISSUER_META:
        key = k.lower().split(" (")[0]
        if key in n or n in key:
            return k
    aliases = {"abu dhabi national oil": "ADNOC", "abu dhabi national energy": "TAQA", "fab": "First Abu Dhabi Bank",
               "adcb": "Abu Dhabi Commercial Bank", "adib": "Abu Dhabi Islamic Bank", "enbd": "Emirates NBD",
               "dib": "Dubai Islamic Bank", "etisalat": "e& (Emirates Telecommunications)", "adq": "ADQ",
               "abu dhabi government": "Emirate of Abu Dhabi", "uae ministry of finance": "UAE Federal Government",
               "sharjah": "Government of Sharjah", "dubai government": "Government of Dubai", "ad ports": "Abu Dhabi Ports (AD Ports)",
               "mubadala": "Mubadala", "aldar": "Aldar", "emaar": "Emaar", "dp world": "DP World", "dewa": "DEWA",
               "dubai electricity": "DEWA", "masdar": "Masdar", "mashreq": "Mashreq"}
    for a, k in aliases.items():
        if a in n:
            return k
    return name.strip()


def deal_id(d: dict) -> str:
    key = f"{d['issuer']}|{d['pricing_date'][:7]}|{round(float(d['tenor_years']), 1)}|{d.get('currency', 'USD')}"
    return hashlib.sha1(key.encode()).hexdigest()[:12]


# ─── Validation against the UST curve on the pricing date ────────────────────
class USTHistory:
    def __init__(self, fred: pd.DataFrame, cols: dict[str, float]):
        self.f = fred[[k for k in cols if k in fred]].dropna(how="all").sort_index()
        self.t = [cols[k] for k in self.f.columns]

    def yield_at(self, d: str, tenor: float) -> float | None:
        try:
            ts = pd.Timestamp(d)
        except ValueError:
            return None
        sub = self.f[self.f.index <= ts]
        if sub.empty or (ts - sub.index[-1]).days > 7:
            return None
        row = sub.iloc[-1]
        pts = sorted((t, v / 100) for t, v in zip(self.t, row.values) if pd.notna(v))
        if len(pts) < 4:
            return None
        return C.monotone_cubic([p[0] for p in pts], [p[1] for p in pts])(min(tenor, 30))


def validate(d: dict, ust: USTHistory) -> dict:
    """Fill the missing one of (yield, spread) from UST history and flag inconsistencies."""
    u = ust.yield_at(d["pricing_date"], float(d["tenor_years"]))
    y, s = d.get("reoffer_yield_pct"), d.get("spread_bp")
    bench = (d.get("spread_benchmark") or "UST").upper()
    d["ust_at_pricing_pct"] = round(u * 100, 3) if u else None
    status = "unverified"
    if u is not None and y and s is not None and "MS" not in bench and "SWAP" not in bench:
        implied = (y / 100 - u) * 1e4
        d["spread_check_bp"] = round(implied - s, 1)
        status = "verified" if abs(implied - s) <= 25 else "inconsistent"
    elif u is not None and y and (s is None or "MS" in bench or "SWAP" in bench):
        d["spread_bp_ust"] = round((y / 100 - u) * 1e4)
        status = "derived (spread from yield − UST)"
    elif u is not None and s is not None and not y and "MS" not in bench:
        d["reoffer_yield_pct"] = round(u * 100 + s / 100, 3)
        status = "derived (yield = UST + spread)"
    if d.get("spread_bp_ust") is None and s is not None and "MS" not in bench and "SWAP" not in bench:
        d["spread_bp_ust"] = s
    if d.get("spread_bp_ust") is not None and not (0 <= d["spread_bp_ust"] <= 700):
        status = "inconsistent"
    if d.get("terms_only"):
        status = "terms only"
    d["check"] = status
    return d


def clean_deal(raw: dict) -> dict | None:
    try:
        pd_ = str(raw.get("pricing_date", ""))[:10]
        dt = date.fromisoformat(pd_ if len(pd_) == 10 else pd_ + "-15")
        t = float(raw.get("tenor_years") or 0)
    except (ValueError, TypeError):
        return None
    if not (0.5 <= t <= 60) or dt > date.today() or dt < date(2018, 1, 1):
        return None
    cur = (raw.get("currency") or "USD").upper()[:3]
    if cur not in ("USD", "AED", "EUR", "GBP", "CNY", "CHF", "JPY", "AUD"):
        return None
    issuer = canon_issuer(str(raw.get("issuer", "")))
    meta = ISSUER_META.get(issuer, {})
    rating = norm_rating(raw.get("rating")) or meta.get("bucket")

    def f(k, lo, hi):
        v = raw.get(k)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if lo <= v <= hi else None
    url = str(raw.get("source_url") or "")
    d = {"issuer": issuer, "pricing_date": dt.isoformat(), "currency": cur,
         "instrument": (raw.get("instrument") or "bond").lower()[:20], "size_mn": f("size_mn", 10, 20000),
         "tenor_years": round(t, 2), "coupon_pct": f("coupon_pct", 0, 15),
         "reoffer_yield_pct": f("reoffer_yield_pct", 0.1, 15), "spread_bp": f("spread_bp", -50, 800),
         "spread_benchmark": (raw.get("spread_benchmark") or "UST")[:10], "rating": rating,
         "rating_source": "reported" if norm_rating(raw.get("rating")) else ("indicative" if rating else None),
         "orderbook_mn": f("orderbook_mn", 10, 100000), "sector": meta.get("sector", "Other"),
         "emirate": meta.get("emirate", ""), "source": str(raw.get("source") or "")[:80],
         "source_url": url if url.startswith("http") else ""}
    if d["reoffer_yield_pct"] is None and d["spread_bp"] is None and d["coupon_pct"] is None:
        d["terms_only"] = True  # size/tenor reported without a pricing level: table only, not the curve
    if d["reoffer_yield_pct"] is None and d["coupon_pct"] is not None and d["spread_bp"] is None:
        d["reoffer_yield_pct"] = d["coupon_pct"]  # priced near par: coupon ~ yield (flagged derived)
        d["yield_from_coupon"] = True
    d["id"] = deal_id(d)
    return d


# ─── Search ──────────────────────────────────────────────────────────────────
PROMPT = """Search for USD (and AED) bonds and sukuk PRICED by the following UAE issuers between {start} and today:
{issuers}
For each deal found in reliable financial reporting (Reuters, Bloomberg, Zawya, IFR, GlobalCapital, The National,
Gulf News, issuer press releases, exchange listings), return: issuer, pricing_date (YYYY-MM-DD; use the 15th if only the
month is known), currency, instrument (bond/sukuk/green bond), size_mn (in millions of the currency), tenor_years,
coupon_pct, reoffer_yield_pct, spread_bp, spread_benchmark ("UST" for spread over US Treasuries, "MS" for mid-swaps),
rating (as reported, e.g. "AA/Aa2"), orderbook_mn, source (publication name), source_url.
One entry per tranche. Use only figures stated in sources; omit unknown fields. Do not invent deals.
Return JSON: {{"deals": [...]}}."""

RECENT_PROMPT = """Search for bonds or sukuk priced by any UAE issuer (sovereign, Abu Dhabi or Dubai government-related
entities, UAE banks or corporates) in the last {days} days. Same fields and rules:
issuer, pricing_date, currency, instrument, size_mn, tenor_years, coupon_pct, reoffer_yield_pct, spread_bp,
spread_benchmark ("UST"/"MS"), rating, orderbook_mn, source, source_url. One entry per tranche; only stated figures.
Return JSON: {{"deals": [...]}}."""


def _search(an, prompt: str) -> list[dict] | None:
    """Deals found, [] if none, None if the search itself failed (quota/outage)."""
    from .analyst import _parse_json
    try:
        resp = an._generate(prompt, dict(temperature=0.0, max_output_tokens=6000,
                                         tools=[an.types.Tool(google_search=an.types.GoogleSearch())]))
    except Exception as e:
        log.warning("issuance search failed: %s", str(e)[:200])
        return None
    try:
        data = _parse_json(resp.text)
        return data.get("deals", []) if isinstance(data, dict) else []
    except Exception:
        return []


_NUM = r"(\d+(?:\.\d+)?)"
RX_SIZE = re.compile(r"(?i)(?:\$|US\$|USD\s?)" + _NUM + r"\s?(bn|billion|b|mln|mn|million|m)\b")
RX_TENOR = re.compile(r"(?i)\b" + _NUM + r"[-\s]?(?:year|yr)\b")
RX_SPREAD = re.compile(r"(?i)(?:T\s?\+\s?" + _NUM + r"|" + _NUM + r"\s?(?:bps|bp|basis points)\s+(?:over|above)\s+(?:US\s+)?Treasur(?:y|ies)|"
                       r"(?:MS|mid-?swaps?)\s?\+\s?" + _NUM + r")")
RX_YIELD = re.compile(r"(?i)(?:yield(?:ing)?|at|coupon of|priced at)\s+" + _NUM + r"\s?%")


def _regex_deals(headlines: list[dict]) -> list[dict]:
    """Zero-cost extraction from headline text: needs issuer, tenor and a spread or yield."""
    out = []
    for h in headlines:
        t = h.get("title", "")
        if not re.search(r"(?i)\b(bond|sukuk|notes?|tranche|debt)\b", t):
            continue
        issuer = canon_issuer(t)
        if issuer not in ISSUER_META:
            continue
        ten = RX_TENOR.search(t)
        sp = RX_SPREAD.search(t)
        yl = RX_YIELD.search(t)
        if not ten:
            continue
        sz = RX_SIZE.search(t)
        size = None
        if sz:
            size = float(sz.group(1)) * (1000 if sz.group(2).lower().startswith("b") else 1)
        spread, bench = None, "UST"
        if sp:
            vals = [g for g in sp.groups() if g]
            spread = float(vals[0]) if vals else None
            bench = "MS" if re.search(r"(?i)MS|mid-?swap", sp.group(0)) else "UST"
        out.append({"issuer": issuer, "pricing_date": (h.get("date") or "")[:10], "currency": "USD",
                    "instrument": "sukuk" if "sukuk" in t.lower() else "bond", "size_mn": size,
                    "tenor_years": float(ten.group(1)), "spread_bp": spread, "spread_benchmark": bench,
                    "reoffer_yield_pct": float(yl.group(1)) if yl else None,
                    "source": h.get("source") or "headline", "source_url": ""})
    return out


def issuer_headlines(names: list[str]) -> list[dict]:
    """Google News search per issuer (free, no quota)."""
    from .news import _gnews_url, _parse
    import requests
    out = []
    for n in names:
        q = f'"{n.split(" (")[0]}" (bond OR sukuk) (priced OR prices OR raises OR sells)'
        try:
            r = requests.get(_gnews_url(q, 730), headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            if r.ok:
                out += [{"title": i["title"], "source": i["source"],
                         "date": i["date"].isoformat() if i["date"] else None} for i in _parse(r.text, "Google News")]
        except Exception as e:
            log.warning("issuer news %s: %s", n, e)
    return out


def _from_headlines(an, headlines: list[dict]) -> list[dict]:
    """Extract deals from news headline text (no search tool needed)."""
    from .analyst import _parse_json
    rel = [h for h in headlines if re.search(r"(?i)\b(bond|sukuk|notes?|tranche|prices?|priced|raises?)\b", h["title"])
           and re.search(r"(?i)(uae|abu dhabi|dubai|sharjah|adnoc|taqa|mubadala|adq|emirates|aldar|emaar|dp world|dewa|masdar|first abu dhabi|mashreq)", h["title"])]
    if not rel:
        return []
    text = "\n".join(f"[{(h.get('date') or '')[:10]}] {h['title']} ({h.get('source', '')})" for h in rel[:40])
    prompt = ("From these news headlines only, list UAE bond/sukuk pricings that state a tenor and at least one of "
              "coupon, yield or spread. Fields: issuer, pricing_date (headline date), currency, instrument, size_mn, "
              "tenor_years, coupon_pct, reoffer_yield_pct, spread_bp, spread_benchmark, rating, source (publication). "
              "Use only what the headline says. JSON {\"deals\": [...]}\n\n" + text)
    try:
        resp = an._generate(prompt, dict(temperature=0.0, max_output_tokens=3000, response_mime_type="application/json",
                                         response_json_schema=DEAL_SCHEMA))
        return _parse_json(resp.text).get("deals", [])
    except Exception as e:
        log.warning("headline extraction failed: %s", str(e)[:200])
        return []


# ─── Comparable curves ───────────────────────────────────────────────────────
def fit_curves(deals: list[dict], asof: date) -> dict:
    """Per rating group, weighted least squares of spread = a + b*ln(tenor) (recent deals weigh more).
    Groups: AA (AA+/AA/AA-), A (A+/A/A-), BBB (BBB+/BBB/BBB-). Needs >= 3 verified/derived USD deals."""
    groups = {"AA": ("AA+", "AA", "AA-"), "A": ("A+", "A", "A-"), "BBB": ("BBB+", "BBB", "BBB-")}
    out = {}
    for g, members in groups.items():
        pts = []
        for d in deals:
            if d.get("currency") != "USD" or d.get("rating") not in members or d.get("spread_bp_ust") is None:
                continue
            if d.get("check") == "inconsistent":
                continue
            age = (asof - date.fromisoformat(d["pricing_date"])).days / 365.25
            pts.append((math.log(max(d["tenor_years"], 0.5)), d["spread_bp_ust"], math.exp(-age / 1.0)))
        if len(pts) < 3:
            continue
        sw = sum(w for *_, w in pts)
        mx = sum(x * w for x, _, w in pts) / sw
        my = sum(y * w for _, y, w in pts) / sw
        vx = sum(w * (x - mx) ** 2 for x, _, w in pts)
        b = sum(w * (x - mx) * (y - my) for x, y, w in pts) / vx if vx > 1e-9 else 0.0
        a = my - b * mx
        resid = [y - (a + b * x) for x, y, _ in pts]
        out[g] = {"a": round(a, 2), "b": round(b, 2), "n": len(pts),
                  "rmse_bp": round(math.sqrt(sum(r * r for r in resid) / len(resid)), 1)}
    return out


# ─── Orchestration ───────────────────────────────────────────────────────────
def load() -> dict:
    try:
        return json.loads(OUT.read_text())
    except Exception:
        return {"deals": [], "progress": {"next_batch": 0, "backfill_done": False}}


def update(an, fred: pd.DataFrame, ust_cols: dict[str, float], headlines: list[dict], max_batches: int = BATCHES_PER_RUN) -> dict:
    db = load()
    prog = db.setdefault("progress", {"next_batch": 0, "backfill_done": False})
    raw: list[dict] = []
    if an is not None:
        if not prog.get("backfill_done"):
            names = [n for n, *_ in ISSUERS]
            for _ in range(max_batches):
                i = prog["next_batch"]
                batch = names[i * BATCH:(i + 1) * BATCH]
                if not batch:
                    prog["backfill_done"] = True
                    break
                found = _search(an, PROMPT.format(start=BACKFILL_START, issuers="\n".join(f"- {n}" for n in batch)))
                if found is None:
                    log.info("backfill paused at batch %d (search unavailable); resumes next run", i)
                    break
                log.info("backfill %s: %d deals", batch, len(found))
                raw += found
                prog["next_batch"] = i + 1
                if (i + 1) * BATCH >= len(names):
                    prog["backfill_done"] = True
                    break
        else:
            raw += _search(an, RECENT_PROMPT.format(days=10)) or []
        raw += _from_headlines(an, headlines)
    # Quota-free path, every run: pattern-match deal terms in headlines (topic + per-issuer searches)
    try:
        heads = headlines + issuer_headlines([n for n, *_ in ISSUERS])
    except Exception:
        heads = headlines
    raw += _regex_deals(heads)
    ust = USTHistory(fred, ust_cols)
    have = {d["id"]: d for d in db.get("deals", [])}
    added = 0
    for r in raw:
        d = clean_deal(r)
        if not d:
            continue
        d = validate(d, ust)
        old = have.get(d["id"])
        # keep the better-checked record when the same tranche is reported twice
        rank = {"verified": 4, "derived (spread from yield − UST)": 3, "derived (yield = UST + spread)": 3, "unverified": 2, "terms only": 1, "inconsistent": 0}
        if old is None or rank.get(d["check"], 0) > rank.get(old.get("check"), 0):
            d["added"] = old.get("added") if old else date.today().isoformat()
            have[d["id"]] = d
            added += old is None
    deals = sorted(have.values(), key=lambda d: d["pricing_date"], reverse=True)
    db.update({"deals": deals, "updated": datetime.utcnow().isoformat(timespec="seconds") + "Z",
               "fits": fit_curves(deals, date.today()), "issuers": [{"name": n, "sector": s, "emirate": e, "bucket": b}
                                                                    for n, s, e, b in ISSUERS]})
    log.info("issuance: %d deals (+%d), backfill %s", len(deals), added,
             "done" if prog.get("backfill_done") else f"batch {prog['next_batch']}")
    OUT.write_text(json.dumps(_clean(db), separators=(",", ":"), default=str))
    return db


def main(argv=None) -> int:
    """Standalone run: python -m engine.issuance [--batches N] [--no-llm]"""
    import argparse
    import os
    import sys
    from . import rates as R
    ap = argparse.ArgumentParser()
    ap.add_argument("--batches", type=int, default=BATCHES_PER_RUN)
    ap.add_argument("--no-llm", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for n in ("httpx", "httpx2", "google_genai"):
        logging.getLogger(n).setLevel(logging.WARNING)
    fred = R.fetch_fred_all(os.getenv("FRED_API_KEY", ""), years=4)
    an = None
    if not a.no_llm and os.getenv("GEMINI_API_KEY"):
        os.environ.setdefault("LLM_BUDGET_S", "900")
        from .analyst import Analyst
        an = Analyst()
    update(an, fred, {k: t for k, (_, t) in R.UST_FRED.items()}, R.fetch_headlines(days=30), max_batches=a.batches)
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
