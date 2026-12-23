"""Probe 3: find the CBUAE EIBOR data source."""
import re
import requests
H = {"User-Agent": "Mozilla/5.0"}
html = requests.get("https://www.centralbank.ae/en/forex-eibor/eibor-rates/", headers=H, timeout=30).text
for pat in [r"https?://[^\"' ]*(?:api|json|ajax|umbraco|eibor|Eibor)[^\"' ]*", r"/umbraco/[^\"' ]+", r"data-[a-z-]*url=\"[^\"]+\"", r"fetch\([^)]{0,200}\)", r"url\s*:\s*['\"][^'\"]+['\"]"]:
    ms = sorted(set(re.findall(pat, html)))
    print("PATTERN", pat, len(ms))
    for m in ms[:40]:
        print("  ", m[:220])
for kw in ["eibor", "EIBOR", "Overnight", "overnight", "O/N", "Tenor", "tenor"]:
    idx = [m.start() for m in re.finditer(kw, html)][:4]
    for i in idx:
        print("CTX", kw, re.sub(r"\s+", " ", html[max(0, i-200): i+300])[:500])
for u in ["https://www.centralbank.ae/umbraco/Surface/Eibor/GetEiborData",
          "https://www.centralbank.ae/umbraco/surface/eiborrates/getdata",
          "https://www.centralbank.ae/en/forex-eibor/eibor-rates/?format=json"]:
    try:
        r = requests.get(u, headers=H, timeout=20); print("TRY", u, r.status_code, r.text[:300].replace("\n", " "))
    except Exception as e:
        print("TRY", u, "ERR", e)
