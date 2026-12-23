"""Rates & Funding page builder -> docs/data/rates.json (+ small history files).

Runs as its own workflow step after the brief, isolated from it: any failure here
leaves the brief, Telegram and the main dashboard untouched.

    python -m engine.rates            # skip if today's rates edition already exists
    python -m engine.rates --force
    python -m engine.rates --no-llm   # no Gemini calls (EIBOR + desk note skipped)

Data (all free, all live unless marked):
  FRED        UST par curve, SOFR, EFFR, IORB, Fed range, ICE BofA credit OAS by rating /
              maturity bucket, EM & EMEA corporate OAS, term premium, RRP, reserves
  Treasury    daily par yield curve CSV (newest print), auction results (fiscaldata)
  NY Fed      SOFR percentiles and volume
  Yahoo       3M SOFR futures strip, Fed funds futures, Treasury futures, MOVE, Brent, DXY
  Gemini      EIBOR fixings via web search (validated), short desk note
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

from . import curves as C
from .data import _fred_series, _retry
from .store import DATA, _clean

log = logging.getLogger("rates")
UA = {"User-Agent": "Mozilla/5.0 (compatible; alpha-terminal/1.0; macro research)"}
OUT = DATA / "rates.json"
HIST = DATA / "rates_history.json"

UST_FRED = {"1M": ("DGS1MO", 1 / 12), "3M": ("DGS3MO", 0.25), "6M": ("DGS6MO", 0.5), "1Y": ("DGS1", 1),
            "2Y": ("DGS2", 2), "3Y": ("DGS3", 3), "5Y": ("DGS5", 5), "7Y": ("DGS7", 7),
            "10Y": ("DGS10", 10), "20Y": ("DGS20", 20), "30Y": ("DGS30", 30)}
TSY_CSV_COLS = {"1 Mo": 1 / 12, "2 Mo": 2 / 12, "3 Mo": 0.25, "4 Mo": 4 / 12, "6 Mo": 0.5, "1 Yr": 1,
                "2 Yr": 2, "3 Yr": 3, "5 Yr": 5, "7 Yr": 7, "10 Yr": 10, "20 Yr": 20, "30 Yr": 30}
OTHER_FRED = {
    "SOFR": "SOFR", "EFFR": "DFF", "IORB": "IORB", "FED_UPPER": "DFEDTARU", "FED_LOWER": "DFEDTARL",
    "SOFR30": "SOFR30DAYAVG", "SOFR90": "SOFR90DAYAVG", "SOFR180": "SOFR180DAYAVG",
    "OAS_IG": "BAMLC0A0CM", "OAS_AAA": "BAMLC0A1CAAA", "OAS_AA": "BAMLC0A2CAA", "OAS_A": "BAMLC0A3CA",
    "OAS_BBB": "BAMLC0A4CBBB",
    "B_1_3": "BAMLC1A0C13Y", "B_3_5": "BAMLC2A0C35Y", "B_5_7": "BAMLC3A0C57Y", "B_7_10": "BAMLC4A0C710Y",
    "B_10_15": "BAMLC7A0C1015Y", "B_15P": "BAMLC8A0C15PY",
    "EM_CORP": "BAMLEMCBPIOAS", "EM_HG": "BAMLEMIBHGCRPIOAS", "EM_HY": "BAMLEMHBHYCRPIOAS",
    "EM_EMEA": "BAMLEMRECRPIEMEAOAS", "EM_ASIA": "BAMLEMRACRPIASIAOAS",
    "TP10": "THREEFYTP10", "REAL5": "DFII5", "REAL10": "DFII10", "BE5": "T5YIE",
    "RRP": "RRPONTSYD", "RESERVES": "WRESBAL",
}
BUCKET_MID = {"B_1_3": 2.0, "B_3_5": 4.0, "B_5_7": 6.0, "B_7_10": 8.5, "B_10_15": 12.5, "B_15P": 22.0}
YAHOO_CONT = {"MOVE": "^MOVE", "BRENT": "BZ=F", "DXY": "DX-Y.NYB", "ZT": "ZT=F", "ZF": "ZF=F",
              "ZN": "ZN=F", "TN": "TN=F", "ZB": "ZB=F", "UB": "UB=F", "USDAED": "AED=X"}
# Treasury futures: contract face, approximate CTD modified duration (for DV01; indicative)
TSY_FUT = {"ZT": ("2Y note", 200_000, 1.9, 2), "ZF": ("5Y note", 100_000, 4.1, 5),
           "ZN": ("10Y note", 100_000, 6.3, 7.5), "TN": ("Ultra 10Y", 100_000, 8.3, 10),
           "ZB": ("Bond", 100_000, 11.5, 18), "UB": ("Ultra bond", 100_000, 17.0, 27)}
NEWS_TOPICS = [
    "UAE bond issuance", "Abu Dhabi bond OR sukuk", "ADNOC bond OR ADNOC sukuk", "TAQA bond",
    "Mubadala bond OR ADQ bond", "GCC debt issuance OR Gulf bond sale", "EIBOR OR \"UAE central bank\" rate",
    "Federal Reserve rate decision", "Treasury yields auction", "SOFR swap rates",
]
GRES = [  # indicative rating bucket only; verify current ratings before use
    {"name": "Emirate of Abu Dhabi", "bucket": "AA", "sector": "Sovereign"},
    {"name": "ADNOC", "bucket": "AA", "sector": "Energy"},
    {"name": "Mubadala", "bucket": "AA", "sector": "Sovereign wealth"},
    {"name": "ADQ", "bucket": "AA", "sector": "Sovereign wealth"},
    {"name": "TAQA", "bucket": "AA-", "sector": "Utilities/energy"},
    {"name": "First Abu Dhabi Bank", "bucket": "AA-", "sector": "Bank"},
]


def dubai_now() -> datetime:
    return datetime.now(ZoneInfo("Asia/Dubai"))


# ─── Fetchers ────────────────────────────────────────────────────────────────
def fetch_fred_all(key: str, years: int = 6) -> pd.DataFrame:
    start = (date.today() - timedelta(days=365 * years)).isoformat()
    out = {}
    series = {**{k: v[0] for k, v in UST_FRED.items()}, **OTHER_FRED}
    for k, sid in series.items():
        try:
            s, _ = _retry(lambda sid=sid: _fred_series(sid, key, start), attempts=2)
            if not s.dropna().empty:
                out[k] = s
        except Exception as e:
            log.warning("FRED %s failed: %s", sid, e)
    return pd.DataFrame(out).sort_index()


def fetch_treasury_par() -> tuple[str, dict[float, float]] | None:
    y = date.today().year
    for yr in (y, y - 1):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"daily-treasury-rates.csv/{yr}/all?type=daily_treasury_yield_curve&field_tdr_date_value={yr}&page&_format=csv")
        try:
            r = requests.get(url, headers=UA, timeout=30)
            if not r.ok or "Date" not in r.text[:50]:
                continue
            from io import StringIO
            df = pd.read_csv(StringIO(r.text))
            row = df.iloc[0]
            pts = {TSY_CSV_COLS[c]: float(row[c]) / 100 for c in TSY_CSV_COLS if c in df and pd.notna(row[c])}
            d = datetime.strptime(str(row["Date"]), "%m/%d/%Y").date().isoformat()
            return d, pts
        except Exception as e:
            log.warning("treasury csv %s: %s", yr, e)
    return None


def fetch_nyfed_sofr(n: int = 30) -> list[dict]:
    try:
        r = requests.get(f"https://markets.newyorkfed.org/api/rates/secured/sofr/last/{n}.json",
                         headers=UA, timeout=20)
        r.raise_for_status()
        out = []
        for x in r.json().get("refRates", []):
            out.append({"date": x.get("effectiveDate"), "rate": x.get("percentRate"),
                        "p1": x.get("percentPercentile1"), "p25": x.get("percentPercentile25"),
                        "p75": x.get("percentPercentile75"), "p99": x.get("percentPercentile99"),
                        "volume_bn": x.get("volumeInBillions")})
        return sorted(out, key=lambda x: x["date"])
    except Exception as e:
        log.warning("nyfed sofr: %s", e)
        return []


def fetch_auctions() -> list[dict]:
    """Latest auction per benchmark term: TreasuryDirect (current), fiscaldata as fallback."""
    td = _auctions_treasurydirect()
    return td if td else _auctions_fiscaldata()


ORDER_TERMS = ["2 Year", "3 Year", "5 Year", "7 Year", "10 Year", "20 Year", "30 Year"]


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _auctions_treasurydirect() -> list[dict]:
    rows = []
    for typ, n in (("Note", 80), ("Bond", 40)):
        try:
            r = requests.get("https://www.treasurydirect.gov/TA_WS/securities/auctioned",
                             params={"format": "json", "type": typ, "pagesize": n}, headers=UA, timeout=30)
            r.raise_for_status()
            rows += r.json()
        except Exception as e:
            log.warning("treasurydirect %s: %s", typ, e)
    out, seen = [], set()
    def adate(x):
        return (x.get("auctionDate") or x.get("competitiveAuctionCloseDate") or "")[:10]
    for x in sorted(rows, key=adate, reverse=True):
        term = (x.get("originalSecurityTerm") or x.get("securityTerm") or "").replace("-", " ")
        if term not in ORDER_TERMS or term in seen or _num(x.get("bidToCoverRatio")) is None:
            continue
        seen.add(term)
        ind = _num(x.get("indirectBiddersCompetitiveParAwarded"))
        pdl = _num(x.get("primaryDealersCompetitiveParAwarded"))
        drc = _num(x.get("directBiddersCompetitiveParAwarded"))
        total = _num(x.get("totalAccepted")) or (sum(v for v in (ind, pdl, drc) if v) or None)
        out.append({"term": term, "date": adate(x), "high_yield": _num(x.get("highYield")),
                    "btc": _num(x.get("bidToCoverRatio")),
                    "indirect_pct": round(ind / total * 100, 1) if ind and total else None,
                    "dealer_pct": round(pdl / total * 100, 1) if pdl and total else None,
                    "size_bn": round(total / 1e9, 1) if total else None,
                    "reopening": (x.get("reopening") or "").lower() == "yes"})
    return sorted(out, key=lambda o: ORDER_TERMS.index(o["term"]))


def _auctions_fiscaldata() -> list[dict]:
    url = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query"
           "?sort=-auction_date&page[size]=120&filter=security_type:in:(Note,Bond)")
    try:
        r = requests.get(url, headers=UA, timeout=30)
        r.raise_for_status()
        rows = r.json().get("data", [])
    except Exception as e:
        log.warning("auctions: %s", e)
        return []

    def num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None
    seen, out = set(), []
    for x in rows:
        term = (x.get("security_term") or "").replace("-", " ")
        if not term or term in seen or (x.get("reopening") or "").lower() == "yes" and term in seen:
            continue
        if num(x.get("bid_to_cover_ratio")) is None:
            continue  # announced but not yet auctioned
        seen.add(term)
        total = num(x.get("total_accepted"))
        ind = num(x.get("indirect_bidder_accepted"))
        pdl = num(x.get("primary_dealer_accepted"))
        out.append({"term": term, "date": x.get("auction_date"), "high_yield": num(x.get("high_yield")),
                    "btc": num(x.get("bid_to_cover_ratio")),
                    "indirect_pct": round(ind / total * 100, 1) if ind and total else None,
                    "dealer_pct": round(pdl / total * 100, 1) if pdl and total else None,
                    "size_bn": round(total / 1e9, 1) if total else None})
    order = ["2 Year", "3 Year", "5 Year", "7 Year", "10 Year", "20 Year", "30 Year"]
    return sorted([o for o in out if o["term"] in order], key=lambda o: order.index(o["term"]))


def _yahoo_last(tickers: list[str], period: str) -> pd.DataFrame:
    import yfinance as yf
    try:
        df = yf.download(tickers, period=period, interval="1d", auto_adjust=False,
                         group_by="column", threads=True, progress=False)
    except Exception as e:
        log.warning("yahoo batch failed: %s", e)
        return pd.DataFrame()
    if df is None or df.empty:
        return pd.DataFrame()
    return df


def futures_codes(asof: date):
    """SR3 quarterly (IMM) contracts ~7y ahead and ZQ monthly ~16 months ahead."""
    mq = {3: "H", 6: "M", 9: "U", 12: "Z"}
    mm = "FGHJKMNQUVXZ"
    sr3 = []
    y, m = asof.year, ((asof.month - 1) // 3) * 3 + 3
    y, m = C.add_months(y, m, -3)
    for k in range(30):
        yy, mmn = C.add_months(y, m, 3 * k)
        start = C.third_wednesday(yy, mmn)
        ey, em = C.add_months(yy, mmn, 3)
        sr3.append({"ticker": f"SR3{mq[mmn]}{yy % 100:02d}.CME", "code": f"{mq[mmn]}{yy % 100:02d}",
                    "start": start, "end": C.third_wednesday(ey, em)})
    zq = []
    for k in range(17):
        yy, mmn = C.add_months(asof.year, asof.month, k)
        zq.append({"ticker": f"ZQ{mm[mmn - 1]}{yy % 100:02d}.CBT", "year": yy, "month": mmn})
    return sr3, zq


def fetch_futures(asof: date):
    sr3, zq = futures_codes(asof)
    df = _yahoo_last([c["ticker"] for c in sr3 + zq], "1mo")
    if df.empty:
        return [], [], {}
    close, vol = df["Close"], df.get("Volume")

    def series(t):
        return close[t].dropna() if t in close else pd.Series(dtype=float)
    sr3_out, zq_out, hist = [], [], {"w1": [], "m1": []}
    for c in sr3:
        s = series(c["ticker"])
        if s.empty:
            continue
        v = int(vol[c["ticker"]].dropna().iloc[-1]) if vol is not None and c["ticker"] in vol and not vol[c["ticker"]].dropna().empty else None
        sr3_out.append({**c, "price": float(s.iloc[-1]), "rate": (100 - float(s.iloc[-1])) / 100,
                        "volume": v, "asof": str(s.index[-1].date())})
        for key, n in (("w1", 5), ("m1", 20)):
            if len(s) > n:
                hist[key].append({"code": c["code"], "rate": (100 - float(s.iloc[-1 - n])) / 100})
    for c in zq:
        s = series(c["ticker"])
        if s.empty:
            continue
        zq_out.append({**c, "rate": (100 - float(s.iloc[-1])) / 100,
                       "rate_w1": (100 - float(s.iloc[-6])) / 100 if len(s) > 5 else None,
                       "rate_m1": (100 - float(s.iloc[-21])) / 100 if len(s) > 20 else None})
    return sr3_out, zq_out, hist


def fetch_yahoo_cont() -> pd.DataFrame:
    df = _yahoo_last(list(YAHOO_CONT.values()), "2y")
    if df.empty:
        return pd.DataFrame()
    close = df["Close"].rename(columns={v: k for k, v in YAHOO_CONT.items()})
    close.index = pd.to_datetime(close.index).tz_localize(None).normalize()
    return close


def fetch_headlines(days: int = 7, per_topic: int = 4) -> list[dict]:
    from .news import _gnews_url, _parse
    items, seen = [], set()
    cutoff = datetime.now(ZoneInfo("UTC")) - timedelta(days=days)
    for q in NEWS_TOPICS:
        try:
            r = requests.get(_gnews_url(q, days), headers=UA, timeout=20)
            if not r.ok:
                continue
            for it in _parse(r.text, "Google News")[:per_topic]:
                key = it["title"].lower().split(" - ")[0][:70]
                if key in seen or (it["date"] and it["date"] < cutoff):
                    continue
                seen.add(key)
                items.append({"title": it["title"], "source": it["source"], "topic": q,
                              "date": it["date"].isoformat() if it["date"] else None})
        except Exception as e:
            log.warning("news %s: %s", q, e)
    return sorted(items, key=lambda x: x["date"] or "", reverse=True)[:40]


# ─── Builders ────────────────────────────────────────────────────────────────
def _last(s: pd.Series):
    s = s.dropna()
    return (float(s.iloc[-1]), str(s.index[-1].date())) if not s.empty else (None, None)


def _ago(s: pd.Series, days: int):
    s = s.dropna()
    if s.empty:
        return None
    target = s.index[-1] - pd.Timedelta(days=days)
    s2 = s[s.index <= target]
    return float(s2.iloc[-1]) if not s2.empty else None


def _hist(s: pd.Series, days: int = 730, step: int = 1, scale: float = 1.0) -> list:
    s = s.dropna()
    s = s[s.index >= s.index[-1] - pd.Timedelta(days=days)] if not s.empty else s
    return [[str(d.date()), round(float(v) * scale, 4)] for d, v in s.iloc[::step].items()]


def build_ust(fred: pd.DataFrame, tsy) -> dict:
    pts, asof = {}, None
    for k, (_, t) in UST_FRED.items():
        if k in fred:
            v, d = _last(fred[k])
            if v is not None:
                pts[t] = v / 100
                asof = max(asof or d, d)
    if tsy and (asof is None or tsy[0] >= asof):
        asof, pts = tsy[0], {**pts, **tsy[1]}
    snaps = {}
    for lab, days in (("1W", 7), ("1M", 30), ("3M", 91), ("1Y", 365)):
        snaps[lab] = {f"{t:.4f}": _ago(fred[k], days) / 100 for k, (_, t) in UST_FRED.items()
                      if k in fred and _ago(fred[k], days) is not None}
    table = []
    for k, (_, t) in UST_FRED.items():
        if k not in fred:
            continue
        s = fred[k].dropna()
        cur = pts.get(t, (float(s.iloc[-1]) / 100) if not s.empty else None)
        prev = float(s.iloc[-1]) if (tsy and str(s.index[-1].date()) < asof) else (float(s.iloc[-2]) if len(s) > 1 else None)
        table.append({"tenor": k, "t": t, "yield": cur,
                      "d1": (cur - prev / 100) if cur is not None and prev is not None else None,
                      "w1": (cur - (_ago(s, 7) or np.nan) / 100) if cur is not None else None,
                      "m1": (cur - (_ago(s, 30) or np.nan) / 100) if cur is not None else None,
                      "y1": (cur - (_ago(s, 365) or np.nan) / 100) if cur is not None else None,
                      "pct5y": round(float((s.iloc[-1260:] <= s.iloc[-1]).mean() * 100)) if len(s) > 250 else None})
    return {"asof": asof, "points": {f"{k:.4f}": v for k, v in sorted(pts.items())}, "snapshots": snaps, "table": table}


def build_sofr_curve(asof: date, spot: float, sr3: list[dict], ust_pts: dict) -> dict:
    liquid = [c for c in sr3 if (c.get("volume") or 0) >= 300]
    use = liquid if len(liquid) >= 8 else sr3
    curve, used = C.sofr_curve_from_futures(asof, spot, use)
    strip_end = used[-1]["t_end"] if used else 0
    max_fut_tenor = max(1, int(math.floor(strip_end)))
    ust_par = C.monotone_cubic(sorted(ust_pts), [ust_pts[k] for k in sorted(ust_pts)])
    par = {}
    for n in range(1, max_fut_tenor + 1):
        par[n] = curve.par_ois(n)
    spread_end = par[max_fut_tenor] - ust_par(max_fut_tenor)
    # Long end: UST par + spread at the last futures-implied tenor (held flat; an estimate)
    long_tenors = [t for t in (6, 7, 8, 9, 10, 12, 15, 20, 25, 30) if t > max_fut_tenor]
    full = dict(par)
    for t in long_tenors:
        full[t] = ust_par(t) + spread_end
    # Rebuild discount curve to 40y: futures DFs to strip end, bootstrap long-end annual par
    ts = [t / 4 for t in range(1, int(strip_end * 4) + 1)]
    dfs = [curve.df(t) for t in ts]
    full_par = C.monotone_cubic(sorted(full), [full[k] for k in sorted(full)])
    acc = {t: curve.df(t) for t in range(1, max_fut_tenor + 1)}
    for n in range(max_fut_tenor + 1, 41):
        s = full_par(min(n, 30))
        ann = sum(C.ACT360 * acc[k] for k in range(1, n))
        acc[n] = (1 - s * ann) / (1 + s * C.ACT360)
    lt = sorted(set(ts) | {float(k) for k in acc})
    vals = {**dict(zip(ts, dfs)), **{float(k): v for k, v in acc.items()}}
    dc = C.DiscountCurve(lt, [vals[t] for t in lt])
    grid = [round(t / 4, 2) for t in range(1, 161)]
    return {
        "strip_end_years": round(strip_end, 2), "futures_max_tenor": max_fut_tenor,
        "swap_spread_at_end_bp": round(spread_end * 1e4, 1),
        "par": {str(k): round(v, 6) for k, v in sorted(full.items())},
        "estimated_from": max_fut_tenor + 1,
        "df_grid": [[t, round(dc.df(t), 8)] for t in grid],
        "contracts": [{"code": c["code"], "start": str(c["start"]), "end": str(c["end"]),
                       "rate": round(c["rate"], 6), "price": c.get("price"), "volume": c.get("volume")}
                      for c in sr3],
        "_dc": dc,
    }


def forward_matrix(dc: C.DiscountCurve) -> dict:
    starts = [0, 0.25, 0.5, 1, 2, 3, 5]
    tenors = [1, 2, 3, 5, 7, 10, 15, 20, 30]
    return {"starts": starts, "tenors": tenors,
            "rates": [[round(dc.par_ois(n, s), 6) for n in tenors] for s in starts]}


def build_credit(fred: pd.DataFrame) -> dict:
    out = {"ratings": {}, "buckets": {}, "em": {}}
    for r in ("AAA", "AA", "A", "BBB"):
        k = f"OAS_{r}"
        if k in fred:
            v, d = _last(fred[k])
            out["ratings"][r] = {"oas_bp": round(v * 100), "asof": d,
                                 "m1_bp": round((v - (_ago(fred[k], 30) or v)) * 100),
                                 "y1_bp": round((v - (_ago(fred[k], 365) or v)) * 100),
                                 "pct5y": round(float((fred[k].dropna().iloc[-1260:] <= v).mean() * 100)),
                                 "history": _hist(fred[k], 730, 3, 100)}
    ig, _ = _last(fred["OAS_IG"]) if "OAS_IG" in fred else (None, None)
    out["ig_oas_bp"] = round(ig * 100) if ig else None
    for k, mid in BUCKET_MID.items():
        if k in fred:
            v, _ = _last(fred[k])
            out["buckets"][k] = {"mid": mid, "oas_bp": round(v * 100),
                                 "mult": round(v / ig, 4) if ig else None}
    for k, lab in (("EM_HG", "EM high grade corp"), ("EM_CORP", "EM corp (all)"), ("EM_EMEA", "EMEA corp"),
                   ("EM_ASIA", "Asia corp"), ("EM_HY", "EM high yield corp")):
        if k in fred:
            v, d = _last(fred[k])
            out["em"][k] = {"label": lab, "oas_bp": round(v * 100), "asof": d,
                            "m1_bp": round((v - (_ago(fred[k], 30) or v)) * 100),
                            "pct5y": round(float((fred[k].dropna().iloc[-1260:] <= v).mean() * 100)),
                            "history": _hist(fred[k], 730, 3, 100)}
    if ig and "EM_HG" in out["em"]:
        out["em_hg_premium_bp"] = out["em"]["EM_HG"]["oas_bp"] - round(ig * 100)
    out["gres"] = GRES
    return out


def build_correlations(fred: pd.DataFrame, yc: pd.DataFrame) -> list[dict]:
    df = pd.DataFrame({
        "UST10": fred.get("10Y"), "UST2": fred.get("2Y"), "IG": fred.get("OAS_IG"),
        "EM_HG": fred.get("EM_HG"), "EMEA": fred.get("EM_EMEA"), "TP10": fred.get("TP10"),
    })
    if not yc.empty:
        df = df.join(yc[[c for c in ("BRENT", "DXY", "MOVE") if c in yc]], how="outer")
    df = df.sort_index().ffill(limit=3)
    chg = pd.DataFrame({
        "UST10": df["UST10"].diff(), "UST2": df["UST2"].diff(), "IG": df["IG"].diff(),
        "EM_HG": df["EM_HG"].diff(), "EMEA": df["EMEA"].diff(),
        "BRENT": np.log(df["BRENT"]).diff() if "BRENT" in df else np.nan,
        "DXY": np.log(df["DXY"]).diff() if "DXY" in df else np.nan,
        "MOVE": df["MOVE"].diff() if "MOVE" in df else np.nan,
    }).dropna(how="all")
    pairs = [("UST10", "BRENT", "UST 10Y vs Brent", "Oil-driven inflation repricing; for GCC issuers oil also drives spreads."),
             ("UST10", "DXY", "UST 10Y vs Dollar", "Positive = US rates driving the dollar (AED peg imports it)."),
             ("EMEA", "BRENT", "EMEA credit spreads vs Brent", "Negative = GCC/EMEA spreads tighten when oil rallies."),
             ("EM_HG", "UST10", "EM HG spreads vs UST 10Y", "Positive = spreads widen as yields rise (all-in cost double-hit)."),
             ("IG", "UST10", "US IG spreads vs UST 10Y", "Negative = spreads cushion rate moves (yield buyers)."),
             ("UST2", "UST10", "UST 2Y vs 10Y changes", "Low = curve twisting rather than parallel moves (hedge-tenor risk)."),
             ("MOVE", "UST10", "Rates vol vs UST 10Y", "Positive = selloffs come with higher vol (options dearer when needed).")]
    out = []
    for a, b, name, hint in pairs:
        if a not in chg or b not in chg:
            continue
        sub = chg[[a, b]].dropna()
        if len(sub) < 300:
            continue
        r60 = sub[a].rolling(60).corr(sub[b]).dropna()
        if r60.empty:
            continue
        base = r60.iloc[-1260:]
        out.append({"name": name, "corr_60d": round(float(r60.iloc[-1]), 2),
                    "corr_3m_ago": round(float(r60.iloc[-64]), 2) if len(r60) > 64 else None,
                    "median_5y": round(float(base.median()), 2), "hint": hint,
                    "history": [[str(d.date()), round(float(v), 3)] for d, v in r60.iloc[-504::3].items()]})
    return out


def build_liquidity(fred: pd.DataFrame, sofr_days: list[dict], sr3: list[dict], yc: pd.DataFrame) -> dict:
    out = {"sofr_days": sofr_days[-30:]}
    if sofr_days:
        last = sofr_days[-1]
        out["sofr_dispersion_bp"] = round(((last.get("p99") or 0) - (last.get("p1") or 0)) * 100) if last.get("p99") else None
        vols = [d["volume_bn"] for d in sofr_days if d.get("volume_bn")]
        out["sofr_volume_bn"] = last.get("volume_bn")
        out["sofr_volume_avg30_bn"] = round(sum(vols) / len(vols)) if vols else None
    for k, lab in (("RRP", "ON RRP usage ($bn)"), ("RESERVES", "Bank reserves ($bn)")):
        if k in fred:
            v, d = _last(fred[k])
            scale = 1 / 1000 if k == "RESERVES" else 1
            out[k.lower()] = {"label": lab, "value": round(v * scale, 1), "asof": d,
                              "m3": round(((_ago(fred[k], 91) or v)) * scale, 1)}
    if not yc.empty and "MOVE" in yc:
        s = yc["MOVE"].dropna()
        out["move"] = {"value": round(float(s.iloc[-1]), 1),
                       "pct2y": round(float((s <= s.iloc[-1]).mean() * 100)),
                       "history": [[str(d.date()), round(float(v), 1)] for d, v in s.iloc[::2].items()]}
    out["futures_depth"] = [{"code": c["code"], "volume": c.get("volume")} for c in sr3 if (c.get("volume") or 0) >= 50]
    return out


def build_tsy_futures(yc: pd.DataFrame) -> list[dict]:
    out = []
    for k, (name, face, dur, tenor) in TSY_FUT.items():
        if yc.empty or k not in yc or yc[k].dropna().empty:
            continue
        px = float(yc[k].dropna().iloc[-1])
        out.append({"code": k, "name": name, "price": round(px, 4), "face": face, "ctd_dur": dur,
                    "tenor": tenor, "dv01": round(face * px / 100 * dur * 1e-4, 2)})
    return out


# ─── Gemini: EIBOR fixings + desk note ───────────────────────────────────────
EIBOR_TENORS = ["ON", "1W", "1M", "3M", "6M", "12M"]
EIBOR_SCHEMA = {"type": "object", "properties": {
    "fixing_date": {"type": "string"}, "source": {"type": "string"},
    **{t: {"type": "number"} for t in EIBOR_TENORS}},
    "required": ["fixing_date", "source"] + EIBOR_TENORS}
NOTE_SCHEMA = {"type": "object", "properties": {
    "headline": {"type": "string"}, "summary": {"type": "string"},
    "issuance_window": {"type": "string"}, "hedging_bias": {"type": "string"},
    "watch": {"type": "array", "items": {"type": "string"}},
    "risks": {"type": "array", "items": {"type": "string"}}},
    "required": ["headline", "summary", "issuance_window", "hedging_bias", "watch", "risks"]}


def fetch_eibor_llm(an, sofr: float) -> dict | None:
    prompt = ("Find the most recent EIBOR (Emirates Interbank Offered Rate) fixings published by the "
              "Central Bank of the UAE for tenors overnight, 1 week, 1 month, 3 months, 6 months and 12 months. "
              "Return the fixing date (YYYY-MM-DD), the source site, and each rate in percent. "
              "Use only figures you found in search results; if a tenor is not found use -1. JSON only.")
    from .analyst import _parse_json
    try:
        resp = an._generate(prompt, dict(
            temperature=0.0, max_output_tokens=1024,
            tools=[an.types.Tool(google_search=an.types.GoogleSearch())]))
        data = _parse_json(resp.text)
    except Exception as e:
        log.warning("EIBOR search failed: %s", str(e)[:200])
        return None
    vals = {t: data.get(t) for t in EIBOR_TENORS}
    ok = {t: float(v) for t, v in vals.items()
          if isinstance(v, (int, float)) and v > 0 and abs(float(v) - sofr * 100) < 1.75}
    if len(ok) < 3:
        log.warning("EIBOR result failed validation: %s", data)
        return None
    try:
        fd = date.fromisoformat(str(data.get("fixing_date"))[:10])
        if (date.today() - fd).days > 10 or fd > date.today():
            log.warning("EIBOR fixing date implausible: %s", fd)
            return None
    except ValueError:
        return None
    return {"fixing_date": fd.isoformat(), "source": str(data.get("source", ""))[:120],
            "rates": {t: v / 100 for t, v in ok.items()}, "method": "web search (Gemini), validated vs SOFR"}


def desk_note(an, digest: str, headlines: list[dict]) -> dict | None:
    heads = "\n".join(f"- {h['title']}" for h in headlines[:20])
    prompt = f"""You are a GCC bond syndicate / treasury desk strategist. Write a terse morning note for a
UAE GRE treasurer deciding when and how to raise USD or AED funding. Use ONLY the figures below; never
invent numbers. No trade recommendations beyond hedging approach. Short sentences.

DATA
{digest}

HEADLINES (titles only)
{heads}

Return JSON: headline (<=12 words), summary (2-3 sentences: rates level/curve, credit backdrop, what changed),
issuance_window (is it a good window to price USD/AED paper now and why, 1-2 sentences),
hedging_bias (pre-hedge / swap / options stance implied by curve, forwards and vol, 1-2 sentences),
watch (3 items), risks (2-3 items)."""
    from .analyst import _parse_json
    try:
        resp = an._generate(prompt, dict(temperature=0.3, max_output_tokens=2048,
                                         response_mime_type="application/json",
                                         response_json_schema=NOTE_SCHEMA))
        return _parse_json(resp.text)
    except Exception as e:
        log.warning("desk note failed: %s", str(e)[:200])
        return None


def digest_text(r: dict) -> str:
    p, L = r["policy"], []
    L.append(f"Fed target {p.get('fed_lower')}-{p.get('fed_upper')}%, IORB {p.get('iorb')}%, EFFR {p.get('effr')}%, SOFR {p.get('sofr')}%")
    if r["ust"]["table"]:
        L.append("UST: " + ", ".join(f"{x['tenor']} {x['yield'] * 100:.2f}% (1m {((x['m1'] or 0) * 1e4):+.0f}bp)"
                                     for x in r["ust"]["table"] if x["yield"] is not None))
    s = r.get("sofr_curve") or {}
    if s.get("par"):
        L.append("SOFR OIS par (futures-implied to {}y): ".format(s.get("futures_max_tenor")) +
                 ", ".join(f"{k}y {v * 100:.2f}%" for k, v in list(s["par"].items())[:10]))
    if r.get("policy_path"):
        last = r["policy_path"][-1]
        L.append(f"Fed funds futures: {last['month']} implied {last['rate'] * 100:.2f}% ({last['chg_bp']:+.0f}bp vs EFFR)")
    c = r["credit"]
    L.append("US corp OAS: " + ", ".join(f"{k} {v['oas_bp']}bp (1m {v['m1_bp']:+}bp)" for k, v in c["ratings"].items()))
    if c.get("em", {}).get("EM_EMEA"):
        e = c["em"]["EM_EMEA"]
        L.append(f"EMEA corp OAS {e['oas_bp']}bp (1m {e['m1_bp']:+}bp, 5y pctile {e['pct5y']})")
    if r.get("eibor"):
        L.append("EIBOR: " + ", ".join(f"{k} {v * 100:.3f}%" for k, v in r["eibor"]["rates"].items()))
    lq = r.get("liquidity", {})
    if lq.get("move"):
        L.append(f"MOVE {lq['move']['value']} (2y pctile {lq['move']['pct2y']})")
    return "\n".join(L)


# ─── Main ────────────────────────────────────────────────────────────────────
def already_done(now: datetime) -> bool:
    if not OUT.exists():
        return False
    try:
        prev = json.loads(OUT.read_text())
        gen = datetime.fromisoformat(prev.get("generated_at", ""))
        return prev.get("note_date") == now.strftime("%Y-%m-%d") and gen.hour >= 5
    except Exception:
        return False


def load_hist() -> dict:
    try:
        return json.loads(HIST.read_text())
    except Exception:
        return {"eibor": [], "sofr_par": []}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for n in ("httpx", "httpx2", "google_genai", "yfinance"):
        logging.getLogger(n).setLevel(logging.WARNING)
    now = dubai_now()
    if not args.force and already_done(now):
        log.info("rates edition for %s already built; skipping", now.date())
        return 0
    key = os.getenv("FRED_API_KEY", "")
    gaps: list[str] = []

    fred = fetch_fred_all(key)
    if fred.empty:
        log.error("no FRED data; aborting rates build")
        return 1
    tsy = fetch_treasury_par()
    if not tsy:
        gaps.append("treasury-par-csv")
    ust = build_ust(fred, tsy)
    asof = date.fromisoformat(ust["asof"])

    def lastv(k):
        return _last(fred[k])[0] if k in fred else None
    sofr_days = fetch_nyfed_sofr()
    sofr = (sofr_days[-1]["rate"] if sofr_days else lastv("SOFR")) or 0
    policy = {"sofr": sofr, "effr": lastv("EFFR"), "iorb": lastv("IORB"),
              "fed_upper": lastv("FED_UPPER"), "fed_lower": lastv("FED_LOWER"),
              "sofr30": lastv("SOFR30"), "sofr90": lastv("SOFR90"), "sofr180": lastv("SOFR180"),
              "cbuae_base_note": "CBUAE Base Rate is anchored to the Fed's IORB",
              "history": {k: _hist(fred[k], 730, 2) for k in ("SOFR", "EFFR", "IORB") if k in fred}}

    sr3, zq, fut_hist = fetch_futures(asof)
    if not sr3:
        gaps.append("sofr-futures")
    sofr_curve, fwd = None, None
    ust_pts = {float(k): v for k, v in ust["points"].items()}
    if sr3:
        try:
            sofr_curve = build_sofr_curve(asof, sofr / 100, sr3, ust_pts)
            fwd = forward_matrix(sofr_curve.pop("_dc"))
        except Exception as e:
            log.error("SOFR curve build failed: %s", e)
            gaps.append("sofr-curve")
    ust_dc = C.bootstrap_semiannual_par(ust_pts)
    ust["df_grid"] = [[round(t / 4, 2), round(ust_dc.df(t / 4), 8)] for t in range(1, 161)]
    ust["zero"] = {str(t): round(C.zero_rate(ust_dc, t), 6) for t in (1, 2, 3, 5, 7, 10, 20, 30)}
    ust["history"] = {k: _hist(fred[k], 730, 2) for k in ("2Y", "5Y", "10Y", "30Y") if k in fred}
    curve_metrics = {}
    if {"2Y", "10Y", "30Y", "3M", "5Y"} <= set(fred.columns):
        s2, s10, s30, s3m, s5 = (fred[k] for k in ("2Y", "10Y", "30Y", "3M", "5Y"))
        for name, ser in (("2s10s", s10 - s2), ("3m10y", s10 - s3m), ("5s30s", s30 - s5),
                          ("2s5s10s fly", 2 * s5 - s2 - s10)):
            ser = ser.dropna()
            curve_metrics[name] = {"bp": round(float(ser.iloc[-1]) * 100), "m1_bp": round(float(ser.iloc[-1] - (_ago(ser, 30) or ser.iloc[-1])) * 100),
                                   "y1_bp": round(float(ser.iloc[-1] - (_ago(ser, 365) or ser.iloc[-1])) * 100),
                                   "pct5y": round(float((ser.iloc[-1260:] <= ser.iloc[-1]).mean() * 100)),
                                   "history": _hist(ser, 730, 3, 100)}
    if "TP10" in fred:
        v, d = _last(fred["TP10"])
        curve_metrics["term_premium_10y"] = {"bp": round(v * 100), "asof": d,
                                             "m1_bp": round((v - (_ago(fred["TP10"], 30) or v)) * 100),
                                             "history": _hist(fred["TP10"], 730, 3, 100)}

    yc = fetch_yahoo_cont()
    if yc.empty:
        gaps.append("yahoo-continuous")
    credit = build_credit(fred)
    correl = build_correlations(fred, yc)
    liquidity = build_liquidity(fred, sofr_days, sr3, yc)
    auctions = fetch_auctions()
    if not auctions:
        gaps.append("treasury-auctions")
    headlines = fetch_headlines()

    result = {
        "note_date": now.strftime("%Y-%m-%d"), "generated_at": now.isoformat(),
        "note_label": now.strftime("%a %d %b %Y, %H:%M GST"),
        "asof": ust["asof"], "policy": policy, "ust": ust, "sofr_curve": sofr_curve,
        "forwards": fwd, "policy_path": C.policy_path(asof, (policy["effr"] or sofr) / 100, zq),
        "policy_path_hist": [{"month": f"{c['year']}-{c['month']:02d}", "w1": c.get("rate_w1"), "m1": c.get("rate_m1")}
                             for c in zq], "futures_hist": fut_hist,
        "curve_metrics": curve_metrics, "credit": credit, "correlations": correl,
        "liquidity": liquidity, "auctions": auctions, "tsy_futures": build_tsy_futures(yc),
        "usdaed": round(float(yc["USDAED"].dropna().iloc[-1]), 4) if not yc.empty and "USDAED" in yc and not yc["USDAED"].dropna().empty else None,
        "headlines": headlines, "eibor": None, "eibor_stale_days": None, "desk_note": None, "gaps": gaps,
    }

    hist = load_hist()
    if sofr_curve:
        hist["sofr_par"] = [h for h in hist.get("sofr_par", []) if h["date"] != ust["asof"]][-400:] + [
            {"date": ust["asof"], "par": sofr_curve["par"]}]
    if not args.no_llm and os.getenv("GEMINI_API_KEY"):
        os.environ.setdefault("LLM_BUDGET_S", "600")
        try:
            from .analyst import Analyst
            an = Analyst()
            eib = fetch_eibor_llm(an, sofr / 100)
            if eib:
                hist["eibor"] = [h for h in hist.get("eibor", []) if h["fixing_date"] != eib["fixing_date"]][-400:] + [eib]
            else:
                gaps.append("eibor-search")
            result["desk_note"] = desk_note(an, digest_text({**result, "eibor": eib or (hist.get("eibor") or [None])[-1]}), headlines)
            try:
                from . import issuance
                issuance.update(an, fred, {k: t for k, (_, t) in UST_FRED.items()}, headlines)
            except Exception as e:
                log.warning("issuance update failed: %s", e)
                gaps.append("issuance")
            result["llm"] = {"model": an.model, **an.usage}
        except Exception as e:
            log.warning("LLM steps skipped: %s", e)
            gaps.append("llm")
    if hist.get("eibor"):
        last = hist["eibor"][-1]
        result["eibor"] = last
        result["eibor_stale_days"] = (date.today() - date.fromisoformat(last["fixing_date"])).days
        result["eibor_history"] = [[h["fixing_date"], h["rates"].get("3M")] for h in hist["eibor"] if h["rates"].get("3M")]
    result["sofr_par_history"] = hist.get("sofr_par", [])[-260:]

    DATA.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(_clean(result), separators=(",", ":"), default=str))
    HIST.write_text(json.dumps(_clean(hist), separators=(",", ":"), default=str))
    log.info("rates.json written (asof %s, gaps %s)", ust["asof"], gaps)
    return 0


if __name__ == "__main__":
    sys.exit(main())
