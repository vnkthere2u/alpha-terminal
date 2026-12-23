"""Offline tests for the Rates & Funding curve maths and builders."""
from datetime import date

import numpy as np
import pandas as pd

from engine import curves as C
from engine import rates as R

ASOF = date(2026, 12, 23)
UST = {1 / 12: .0431, 0.25: .0445, 0.5: .0465, 1: .0476, 2: .0486, 3: .0486, 5: .0486, 7: .0493,
       10: .0502, 20: .0544, 30: .0541}


def _strip(flat=None):
    sr3, _ = R.futures_codes(ASOF)
    out = []
    for i, c in enumerate(sr3):
        if c["end"] <= ASOF:
            continue
        px = 95.5 if flat is None else 100 - flat * 100
        out.append({**c, "price": px, "rate": (100 - px) / 100, "volume": 5000 if i < 24 else 10})
    return out


def test_third_wednesday_and_codes():
    assert C.third_wednesday(2027, 3) == date(2027, 3, 17)
    sr3, zq = R.futures_codes(ASOF)
    assert sr3[1]["code"] == "Z26" and sr3[1]["start"] == date(2026, 12, 16)
    assert zq[0]["ticker"] == "ZQZ26.CBT" and len(zq) == 17


def test_flat_futures_give_flat_ois_curve():
    curve, used = C.sofr_curve_from_futures(ASOF, 0.045, _strip(flat=0.045))
    for t in (1, 2, 3, 5):
        # quarterly-compounded 4.5% expressed as annual OIS par ~ 4.57%
        assert abs(curve.par_ois(t) - 0.0457) < 0.0006
    assert abs(curve.par_ois(2, 1) - curve.par_ois(2)) < 0.0005  # forward = spot on a flat curve


def test_ust_bootstrap_reprices_par():
    dc = C.bootstrap_semiannual_par(UST)
    for t in (1, 2, 5, 10, 20, 30):
        assert abs(C.par_from_curve_semiannual(dc, t) - UST[t]) < 2e-5


def test_monotone_interp_stays_within_neighbours():
    xs = sorted(UST)
    f = C.monotone_cubic(xs, [UST[x] for x in xs])
    assert min(UST[5], UST[7]) <= f(6) <= max(UST[5], UST[7])
    assert abs(f(10) - UST[10]) < 1e-12


def test_build_sofr_curve_extends_and_flags_estimate():
    sc = R.build_sofr_curve(ASOF, 0.0417, _strip(), UST)
    sc.pop("_dc")
    assert sc["futures_max_tenor"] >= 5
    assert sc["estimated_from"] == sc["futures_max_tenor"] + 1
    assert set(["1", "5", "10", "30"]) <= set(sc["par"])
    assert len(sc["df_grid"]) == 160 and all(0 < d <= 1 for _, d in sc["df_grid"])


def test_bachelier_atm_closed_form():
    v = C.bachelier(0.04, 0.04, 0.01, 1.0)
    assert abs(v - 0.01 / np.sqrt(2 * np.pi)) < 1e-9


def test_policy_path_changes():
    p = C.policy_path(ASOF, 0.041, [{"year": 2027, "month": 6, "rate": 0.0395}, {"year": 2026, "month": 11, "rate": 0.04}])
    assert p == [{"month": "2027-06", "rate": 0.0395, "chg_bp": -15.0}]


def test_credit_and_correlation_builders():
    idx = pd.bdate_range("2021-01-01", "2026-12-22")
    rng = np.random.default_rng(3)
    f = pd.DataFrame(index=idx)
    for k in list(R.UST_FRED) + list(R.OTHER_FRED):
        f[k] = 4 + np.cumsum(rng.normal(0, 0.02, len(idx)))
    for k in ("OAS_IG", "OAS_AAA", "OAS_AA", "OAS_A", "OAS_BBB", "EM_HG", "EM_EMEA", "B_1_3", "B_3_5",
              "B_5_7", "B_7_10", "B_10_15", "B_15P"):
        f[k] = 1 + np.abs(rng.normal(0, 0.05, len(idx)))
    cr = R.build_credit(f)
    assert set(cr["ratings"]) == {"AAA", "AA", "A", "BBB"} and cr["buckets"]["B_5_7"]["mult"] > 0
    yc = pd.DataFrame({"BRENT": 80 + np.cumsum(rng.normal(0, 1, len(idx))),
                       "DXY": 100 + np.cumsum(rng.normal(0, .3, len(idx))),
                       "MOVE": 90 + np.cumsum(rng.normal(0, 1, len(idx)))}, index=idx)
    co = R.build_correlations(f, yc)
    assert co and all(-1 <= c["corr_60d"] <= 1 for c in co)
    u = R.build_ust(f, None)
    assert u["table"] and "1M" in u["snapshots"]


def test_eibor_validation_rejects_bad_values():
    class FakeAn:
        class types:
            Tool = staticmethod(lambda **k: k)
            GoogleSearch = staticmethod(lambda: None)

        def __init__(self, payload):
            self.payload = payload

        def _generate(self, prompt, cfg):
            return type("Resp", (), {"text": self.payload})()
    today = date.today().isoformat()
    good = '{"fixing_date":"%s","source":"cbuae","ON":4.1,"1W":4.15,"1M":4.2,"3M":4.3,"6M":4.4,"12M":4.5}' % today
    bad = '{"fixing_date":"%s","source":"x","ON":9.1,"1W":9.2,"1M":-1,"3M":-1,"6M":-1,"12M":-1}' % today
    assert R.fetch_eibor_llm(FakeAn(good), 0.0417)["rates"]["3M"] == 0.043
    assert R.fetch_eibor_llm(FakeAn(bad), 0.0417) is None


def test_issuance_clean_validate_and_fit():
    from engine import issuance as I
    idx = pd.bdate_range("2023-01-01", "2026-12-22")
    f = pd.DataFrame({k: 4.0 + 0.02 * t for k, t in {"1Y": 1, "2Y": 2, "5Y": 5, "7Y": 7, "10Y": 10, "30Y": 30}.items()}, index=idx)
    u = I.USTHistory(f, {"1Y": 1, "2Y": 2, "5Y": 5, "7Y": 7, "10Y": 10, "30Y": 30})
    good = I.validate(I.clean_deal({"issuer": "Abu Dhabi National Oil Company", "pricing_date": "2025-05-14", "currency": "USD",
                                    "tenor_years": 10, "reoffer_yield_pct": 5.0, "spread_bp": 80, "rating": "Aa2", "source": "r"}), u)
    assert good["issuer"] == "ADNOC" and good["rating"] == "AA" and good["check"] == "verified"
    bad = I.validate(I.clean_deal({"issuer": "Aldar", "pricing_date": "2024-03-10", "currency": "USD", "tenor_years": 10,
                                   "reoffer_yield_pct": 9.9, "spread_bp": 90, "source": "x"}), u)
    assert bad["check"] == "inconsistent"
    assert I.clean_deal({"issuer": "X", "pricing_date": "2099-01-01", "tenor_years": 5, "coupon_pct": 4}) is None
    deals = [dict(good, tenor_years=t, spread_bp_ust=s, id=str(t)) for t, s in ((3, 55), (5, 65), (10, 80), (30, 110))]
    fit = I.fit_curves(deals + [bad], date(2026, 12, 23))["AA"]
    assert fit["n"] == 4 and fit["b"] > 0


def test_issuance_headline_regex():
    from engine import issuance as I
    d = I._regex_deals([{"title": "ADNOC prices $1.5 billion 10-year bond at 85 bps over Treasuries", "date": "2025-05-14", "source": "R"}])
    assert d and d[0]["tenor_years"] == 10 and d[0]["spread_bp"] == 85 and d[0]["size_mn"] == 1500
