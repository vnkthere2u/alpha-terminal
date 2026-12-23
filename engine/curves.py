"""Curve maths for the Rates & Funding page (pure functions, no I/O).

Conventions
  * Times are in years from the valuation date (ACT/365.25).
  * SOFR OIS: annual fixed vs compounded SOFR, ACT/360 accruals (alpha = days/360).
  * UST par yields: semi-annual bond-equivalent; bootstrapped to discount factors.
  * Discount factors are interpolated log-linearly (piecewise-flat forwards).
"""

from __future__ import annotations

import math
from bisect import bisect_left
from datetime import date, timedelta

Y = 365.25
ACT360 = 365.25 / 360.0  # one year of ACT/360 accrual


# ─── Dates ───────────────────────────────────────────────────────────────────
def third_wednesday(y: int, m: int) -> date:
    d = date(y, m, 1)
    first_wed = d + timedelta(days=(2 - d.weekday()) % 7)
    return first_wed + timedelta(days=14)


def add_months(y: int, m: int, k: int) -> tuple[int, int]:
    idx = y * 12 + (m - 1) + k
    return idx // 12, idx % 12 + 1


def yf(d0: date, d1: date) -> float:
    return (d1 - d0).days / Y


# ─── Interpolation ───────────────────────────────────────────────────────────
def monotone_cubic(xs: list[float], ys: list[float]):
    """Fritsch-Carlson monotone cubic Hermite interpolant; flat-slope extrapolation."""
    n = len(xs)
    if n == 1:
        return lambda x: ys[0]
    h = [xs[i + 1] - xs[i] for i in range(n - 1)]
    d = [(ys[i + 1] - ys[i]) / h[i] for i in range(n - 1)]
    m = [0.0] * n
    m[0], m[-1] = d[0], d[-1]
    for i in range(1, n - 1):
        m[i] = 0.0 if d[i - 1] * d[i] <= 0 else (d[i - 1] + d[i]) / 2
    for i in range(n - 1):
        if d[i] == 0:
            m[i] = m[i + 1] = 0.0
            continue
        a, b = m[i] / d[i], m[i + 1] / d[i]
        s = a * a + b * b
        if s > 9:
            t = 3 / math.sqrt(s)
            m[i], m[i + 1] = t * a * d[i], t * b * d[i]

    def f(x: float) -> float:
        if x <= xs[0]:
            return ys[0] + m[0] * (x - xs[0]) if x >= xs[0] - 1e-12 else ys[0]
        if x >= xs[-1]:
            return ys[-1]
        i = min(bisect_left(xs, x) - 1, n - 2)
        i = max(i, 0)
        t = (x - xs[i]) / h[i]
        h00, h10 = 2 * t**3 - 3 * t**2 + 1, t**3 - 2 * t**2 + t
        h01, h11 = -2 * t**3 + 3 * t**2, t**3 - t**2
        return h00 * ys[i] + h10 * h[i] * m[i] + h01 * ys[i + 1] + h11 * h[i] * m[i + 1]
    return f


class DiscountCurve:
    """Log-linear interpolation of discount factors; flat-forward extrapolation."""

    def __init__(self, ts: list[float], dfs: list[float]):
        pts = sorted({round(t, 10): df for t, df in zip(ts, dfs)}.items())
        if not pts or pts[0][0] > 0:
            pts = [(0.0, 1.0)] + pts
        self.ts = [p[0] for p in pts]
        self.ln = [math.log(p[1]) for p in pts]

    def df(self, t: float) -> float:
        ts, ln = self.ts, self.ln
        if t <= 0:
            return 1.0
        if t >= ts[-1]:
            slope = (ln[-1] - ln[-2]) / (ts[-1] - ts[-2])
            return math.exp(ln[-1] + slope * (t - ts[-1]))
        i = bisect_left(ts, t)
        w = (t - ts[i - 1]) / (ts[i] - ts[i - 1])
        return math.exp(ln[i - 1] + w * (ln[i] - ln[i - 1]))

    def fwd(self, t1: float, t2: float, basis: float = 1.0) -> float:
        """Simple forward rate between t1 and t2 (accrual = (t2-t1)*basis)."""
        return (self.df(t1) / self.df(t2) - 1) / ((t2 - t1) * basis)

    def par_ois(self, tenor: float, start: float = 0.0) -> float:
        """Par rate of an annual-pay OIS swap (ACT/360) starting at `start`."""
        n = max(1, round(tenor))
        pays = [start + tenor * (k + 1) / n for k in range(n)]
        prev, ann = start, 0.0
        for p in pays:
            ann += (p - prev) * ACT360 * self.df(p)
            prev = p
        return (self.df(start) - self.df(pays[-1])) / ann

    def annuity(self, tenor: float, start: float = 0.0) -> float:
        n = max(1, round(tenor))
        prev, ann = start, 0.0
        for k in range(n):
            p = start + tenor * (k + 1) / n
            ann += (p - prev) * ACT360 * self.df(p)
            prev = p
        return ann


# ─── SOFR curve from 3M SOFR futures ─────────────────────────────────────────
def sofr_curve_from_futures(asof: date, spot: float, contracts: list[dict]) -> tuple[DiscountCurve, list[dict]]:
    """Chain 3M SOFR futures (IMM periods) into discount factors.

    contracts: [{"start": date, "end": date, "rate": decimal}] sorted by start.
    A contract whose period began before `asof` is applied from `asof` to its end.
    The stub from asof to the first contract start (if any) uses spot SOFR.
    No convexity adjustment is applied (a few bp by year 5; noted on the page).
    """
    ts, dfs, used = [0.0], [1.0], []
    cur_t, cur_df = 0.0, 1.0
    for c in sorted(contracts, key=lambda c: c["start"]):
        if c["end"] <= asof:
            continue
        s, e = max(c["start"], asof), c["end"]
        ts_s, ts_e = yf(asof, s), yf(asof, e)
        if ts_s > cur_t + 1e-9:  # stub / gap at spot rate
            days = (s - asof).days - round(cur_t * Y)
            cur_df = cur_df / (1 + spot * days / 360)
            cur_t = ts_s
            ts.append(cur_t)
            dfs.append(cur_df)
        if ts_s < cur_t - 1e-9:  # overlapping (shouldn't happen for IMM strip)
            continue
        days = (e - s).days
        cur_df = cur_df / (1 + c["rate"] * days / 360)
        cur_t = ts_e
        ts.append(cur_t)
        dfs.append(cur_df)
        used.append({**c, "t_start": round(ts_s, 4), "t_end": round(ts_e, 4)})
    return DiscountCurve(ts, dfs), used


# ─── UST par curve -> discount factors (semi-annual bootstrap) ───────────────
def bootstrap_semiannual_par(par_points: dict[float, float], max_t: float = 30.0) -> DiscountCurve:
    """par_points: {tenor_years: par_yield_decimal}. Tenors < 1y are treated as zero-coupon
    bill yields (bond-equivalent). Coupon bonds from 1y at 0.5y steps via monotone cubic par."""
    xs = sorted(par_points)
    f = monotone_cubic(xs, [par_points[x] for x in xs])
    ts, dfs = [], []
    for t in [x for x in xs if x < 1]:
        y = par_points[t]
        ts.append(t)
        dfs.append(1 / (1 + y / 2) ** (2 * t))
    grid = [0.5 * k for k in range(1, int(max_t * 2) + 1)]
    known: dict[float, float] = {}
    tmp = DiscountCurve(ts or [0.0001], dfs or [1.0])
    for t in grid:
        c = f(t)
        if t < 1:
            known[t] = 1 / (1 + c / 2) ** (2 * t)
            continue
        coupons = sum(c / 2 * known.get(s, tmp.df(s)) for s in grid if s < t - 1e-9)
        known[t] = (1 - coupons) / (1 + c / 2)
    allt = sorted(set(ts) | set(known))
    vals = {**dict(zip(ts, dfs)), **known}
    return DiscountCurve(allt, [vals[t] for t in allt])


def par_from_curve_semiannual(curve: DiscountCurve, t: float) -> float:
    n = max(1, round(t * 2))
    ann = sum(0.5 * curve.df(k / 2) for k in range(1, n + 1))
    return 2 * (1 - curve.df(n / 2)) / (2 * ann) if ann else float("nan")


def zero_rate(curve: DiscountCurve, t: float) -> float:
    """Continuously-compounded zero rate."""
    return -math.log(curve.df(t)) / t if t > 0 else float("nan")


# ─── Fed funds futures -> monthly policy path ────────────────────────────────
def policy_path(asof: date, effr: float, zq: list[dict]) -> list[dict]:
    """zq: [{"year","month","rate"}] monthly average EFFR implied (decimal)."""
    out = []
    for c in sorted(zq, key=lambda c: (c["year"], c["month"])):
        if (c["year"], c["month"]) < (asof.year, asof.month):
            continue
        out.append({"month": f"{c['year']}-{c['month']:02d}", "rate": c["rate"],
                    "chg_bp": round((c["rate"] - effr) * 1e4, 1)})
    return out


# ─── Option maths (Bachelier / normal model) ─────────────────────────────────
def _npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bachelier(fwd: float, strike: float, vol: float, t: float, call: bool = True) -> float:
    """Undiscounted normal-model option value per unit of annuity; vol in decimal (0.01 = 100bp)."""
    if t <= 0 or vol <= 0:
        return max(0.0, (fwd - strike) if call else (strike - fwd))
    s = vol * math.sqrt(t)
    d = (fwd - strike) / s
    return (fwd - strike) * _ncdf(d) + s * _npdf(d) if call else (strike - fwd) * _ncdf(-d) + s * _npdf(d)
