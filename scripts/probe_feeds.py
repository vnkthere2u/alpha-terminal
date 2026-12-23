import requests, re, xml.etree.ElementTree as ET
H={"User-Agent":"Mozilla/5.0 (compatible; alpha-terminal/1.0)"}
feeds={
 "investinglive":"https://investinglive.com/feed/",
 "forexlive":"https://www.forexlive.com/feed/news",
 "fxstreet_news":"https://www.fxstreet.com/rss/news",
 "fxstreet_cal":"https://www.fxstreet.com/rss/economic-calendar",
 "cnbc_econ":"https://www.cnbc.com/id/20910258/device/rss/rss.html",
 "cnbc_markets":"https://www.cnbc.com/id/10000664/device/rss/rss.html",
 "cnbc_world":"https://www.cnbc.com/id/100727362/device/rss/rss.html",
 "marketwatch_top":"https://feeds.content.dowjones.io/public/rss/mw_topstories",
 "marketwatch_bulletins":"https://feeds.content.dowjones.io/public/rss/mw_bulletins",
 "yahoo_fin":"https://finance.yahoo.com/news/rssindex",
 "investing_econ":"https://www.investing.com/rss/news_14.rss",
 "investing_cb":"https://www.investing.com/rss/news_95.rss",
 "ft_markets":"https://www.ft.com/markets?format=rss",
 "zawya":"https://www.zawya.com/sitemaps/en/rss",
 "thenational_biz":"https://www.thenationalnews.com/arc/outboundfeeds/rss/category/business/?outputType=xml",
 "gulfnews_biz":"https://gulfnews.com/feeds/business.xml",
 "economictimes_mkts":"https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
 "livemint_mkts":"https://www.livemint.com/rss/markets",
 "oilprice":"https://oilprice.com/rss/main",
 "kitco":"https://www.kitco.com/rss/KitcoNews.xml",
}
for k,u in feeds.items():
    try:
        r=requests.get(u,headers=H,timeout=20)
        items=[]
        if r.ok:
            try:
                root=ET.fromstring(r.content)
                for it in root.iter():
                    if it.tag.lower().endswith("item") or it.tag.lower().endswith("entry"):
                        f={c.tag.split("}")[-1].lower():(c.text or "") for c in it}
                        items.append(f)
            except Exception as e:
                pass
        d=items[0] if items else {}
        desc=re.sub(r"<[^>]+>"," ",d.get("description","") or d.get("summary","") or d.get("encoded",""))
        print(f"{k:22} HTTP {r.status_code} items={len(items)} | {d.get('title','')[:80]} | date={d.get('pubdate','') or d.get('updated','')} | desc={len(desc)} {' '.join(desc.split())[:160]}")
    except Exception as e:
        print(k,"ERR",str(e)[:80])
