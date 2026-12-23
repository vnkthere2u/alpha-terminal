"""Probe 2: SOFR/FF futures depth on Yahoo and CBUAE EIBOR table layout."""
import re
import requests
import yfinance as yf

codes = "FGHJKMNQUVXZ"
print("SR3 quarterly strip:")
for y in range(26, 33):
    for m in "HMUZ":
        t = f"SR3{m}{y}.CME"
        try:
            h = yf.Ticker(t).history(period="5d")
            v = f"{h['Close'].iloc[-1]:.4f} vol={int(h['Volume'].iloc[-1])}" if not h.empty else "empty"
        except Exception as e:
            v = "ERR"
        print(t, v)
print("ZQ monthly:")
for y in (26, 27, 28):
    for m in codes:
        t = f"ZQ{m}{y}.CBT"
        try:
            h = yf.Ticker(t).history(period="5d")
            v = f"{h['Close'].iloc[-1]:.4f}" if not h.empty else "empty"
        except Exception:
            v = "ERR"
        print(t, v)
r = requests.get("https://www.centralbank.ae/en/forex-eibor/eibor-rates/", headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
html = r.text
for kw in ["Overnight", "1 Week", "1 Month", "3 Months", "6 Months", "12 Months", "1 Year", "EIBOR"]:
    for mt in list(re.finditer(re.escape(kw), html))[:3]:
        s = html[max(0, mt.start()-150): mt.end()+400]
        print("=== ", kw, ":", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " | ", s))[:500])
i = html.find("<table")
print("TABLES", html.count("<table"))
while i != -1 and i < len(html):
    j = html.find("</table>", i)
    print("---TABLE---", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " | ", html[i:j]))[:1500])
    i = html.find("<table", j)
