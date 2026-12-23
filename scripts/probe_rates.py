"""One-off probe: which free data sources for the Rates & Funding page respond from GitHub runners."""
import json
import os
import re

import requests

UA = {"User-Agent": "Mozilla/5.0 (compatible; alpha-terminal/1.0)"}
KEY = os.environ.get("FRED_API_KEY", "")


def fred(sid):
    try:
        r = requests.get("https://api.stlouisfed.org/fred/series/observations",
                         params={"series_id": sid, "api_key": KEY, "file_type": "json",
                                 "sort_order": "desc", "limit": 3}, timeout=20)
        if not r.ok:
            return f"HTTP {r.status_code}"
        obs = [o for o in r.json().get("observations", []) if o["value"] != "."]
        return f"{obs[0]['date']} {obs[0]['value']}" if obs else "empty"
    except Exception as e:
        return f"ERR {e}"


FRED = ["SOFR", "SOFR30DAYAVG", "SOFR90DAYAVG", "SOFR180DAYAVG", "SOFRINDEX", "IORB", "DFEDTARU", "DFEDTARL",
        "DGS1MO", "DGS3MO", "DGS6MO", "DGS1", "DGS2", "DGS3", "DGS5", "DGS7", "DGS10", "DGS20", "DGS30",
        "BAMLC0A1CAAA", "BAMLC0A2CAA", "BAMLC0A3CA", "BAMLC0A4CBBB", "BAMLC0A0CM",
        "BAMLC0A1CAAAEY", "BAMLC0A2CAAEY", "BAMLC0A3CAEY", "BAMLC0A4CBBBEY",
        "BAMLC1A0C13Y", "BAMLC2A0C35Y", "BAMLC3A0C57Y", "BAMLC4A0C710Y", "BAMLC7A0C1015Y", "BAMLC8A0C15PY",
        "BAMLEMCBPIOAS", "BAMLEMIBHGCRPIOAS", "BAMLEMHBHYCRPIOAS", "BAMLEMRECRPIEMEAOAS", "BAMLEMCBPIEY",
        "BAMLEMIBHGCRPIEY", "BAMLEMRACRPIASIAOAS", "BAMLEMNSNFCRPIOAS", "BAMLEMFSFCRPIOAS",
        "THREEFYTP10", "T10Y2Y", "T10Y3M", "DFII5", "DFII10", "T5YIE", "RRPONTSYD", "WRESBAL",
        "IRLTLT01AEM156N", "INTDSRAEM193N"]

out = {"fred": {s: fred(s) for s in FRED}}

import yfinance as yf  # noqa: E402

yahoo = ["^IRX", "^FVX", "^TNX", "^TYX", "ZQ=F", "SR3=F", "ZT=F", "ZF=F", "ZN=F", "ZB=F", "AED=X",
         "SR3H27.CME", "SR3Z26.CME", "SR3M27.CME", "ZQF27.CBT", "ZQG27.CBT", "ZQZ27.CBT", "SR1=F", "SR3Z27.CME"]
yres = {}
for t in yahoo:
    try:
        h = yf.Ticker(t).history(period="5d")
        yres[t] = f"{h.index[-1].date()} {h['Close'].iloc[-1]:.4f}" if not h.empty else "empty"
    except Exception as e:
        yres[t] = f"ERR {str(e)[:80]}"
out["yahoo"] = yres

web = {
    "nyfed_sofr": "https://markets.newyorkfed.org/api/rates/secured/sofr/last/1.json",
    "nyfed_all": "https://markets.newyorkfed.org/api/rates/all/latest.json",
    "treasury_par_csv": "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/2026/all?type=daily_treasury_yield_curve&field_tdr_date_value=2026&page&_format=csv",
    "treasurydirect_auctions": "https://www.treasurydirect.gov/TA_WS/securities/auctioned?format=json&type=Note&pagesize=3",
    "fiscaldata_auctions": "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query?sort=-auction_date&page[size]=3",
    "cbuae_eibor": "https://www.centralbank.ae/en/forex-eibor/eibor-rates/",
    "cbuae_eibor_alt": "https://www.centralbank.ae/umbraco/Surface/Eibor/GetEiborRates",
    "chatham": "https://www.chathamfinancial.com/technology/us-market-rates",
    "chatham_api": "https://www.chathamfinancial.com/getrates/31120",
    "cme_sofr_futures": "https://www.cmegroup.com/CmeWS/mvc/Quotes/Future/8462/G",
    "gnews": "https://news.google.com/rss/search?q=ADNOC+bond+when:7d&hl=en-US&gl=US&ceid=US:en",
}
wres = {}
for k, u in web.items():
    try:
        r = requests.get(u, headers=UA, timeout=25)
        body = r.text[:300].replace("\n", " ")
        wres[k] = f"HTTP {r.status_code} len={len(r.text)} :: {body[:200]}"
        if k.startswith("cbuae") and r.ok:
            nums = re.findall(r"\b\d\.\d{3,5}\b", r.text)
            wres[k] += f" :: nums={nums[:12]}"
    except Exception as e:
        wres[k] = f"ERR {str(e)[:120]}"
out["web"] = wres
print(json.dumps(out, indent=1))
