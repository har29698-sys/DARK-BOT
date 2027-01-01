"""Small public-web search adapter for DARK-BOT (links only; no media ripping).

search_web() tries several providers in order and returns the first non-empty
result set. A provider that raises or returns nothing hands over to the next one.
"""
import logging
import re
import requests
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import urlparse, parse_qs, unquote, quote

log = logging.getLogger("dark_search")

BROWSER_UA = "Mozilla/5.0 (compatible; DARK-BOT/1.0)"
WIKI_UA = "DARK-BOT/1.0 (Rubika chat bot; web search; https://github.com/har29698-sys/DARK-BOT)"
TIMEOUT = 15


class ResultParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items=[]
        self.current=None
        self.capture=False
    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag=="a" and "result__a" in a.get("class",""):
            self.current={"url":a.get("href",""),"title":""}
            self.capture=True
    def handle_data(self,data):
        if self.capture and self.current:
            self.current["title"] += data
    def handle_endtag(self,tag):
        if tag=="a" and self.capture and self.current:
            url=self.current["url"]
            if url.startswith("//"): url="https:"+url
            if "duckduckgo.com/l/?" in url:
                url=unquote(parse_qs(urlparse(url).query).get("uddg",[""])[0])
            parsed=urlparse(url)
            if parsed.scheme in ("http","https") and parsed.netloc and self.current["title"].strip():
                self.items.append({"title":re.sub(r"\s+"," ",self.current["title"]).strip()[:180],"url":url})
            self.current=None
            self.capture=False


def _clean_item(title, url):
    title=re.sub(r"\s+", " ", str(title or "")).strip()[:180]
    parsed=urlparse(str(url or "").strip())
    if parsed.scheme in ("http","https") and parsed.netloc and title:
        return {"title":title,"url":parsed.geturl()}
    return None


def _dedupe(items, limit):
    unique=[]
    seen=set()
    for item in items:
        if item and item["url"] not in seen:
            seen.add(item["url"])
            unique.append(item)
        if len(unique)>=limit: break
    return unique


def _search_duckduckgo(query, limit):
    response=requests.get(
        "https://html.duckduckgo.com/html/",
        params={"q":query},
        headers={"User-Agent":BROWSER_UA},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    parser=ResultParser()
    parser.feed(response.text)
    return _dedupe(parser.items, limit)


def _search_bing_rss(query, limit):
    response=requests.get(
        "https://www.bing.com/search",
        params={"format":"rss","q":query},
        headers={"User-Agent":BROWSER_UA},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    root=ET.fromstring(response.content)
    items=[]
    for node in root.iter("item"):
        items.append(_clean_item(node.findtext("title"), node.findtext("link")))
    return _dedupe(items, limit)


def _search_fa_wikipedia(query, limit):
    response=requests.get(
        "https://fa.wikipedia.org/w/api.php",
        params={"action":"query","list":"search","format":"json","srsearch":query,"srlimit":limit},
        headers={"User-Agent":WIKI_UA},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    data=response.json()
    hits=(data.get("query") or {}).get("search") or []
    items=[]
    for hit in hits:
        title=str(hit.get("title") or "")
        if title:
            items.append(_clean_item(title, "https://fa.wikipedia.org/wiki/"+quote(title.replace(" ","_"))))
    return _dedupe(items, limit)


PROVIDERS=(
    ("duckduckgo", _search_duckduckgo),
    ("bing_rss", _search_bing_rss),
    ("fa_wikipedia", _search_fa_wikipedia),
)


def search_web(query, limit=5):
    query=str(query or "").strip()[:250]
    if not query: return []
    limit=max(1,min(int(limit),8))
    errors=[]
    for name, provider in PROVIDERS:
        try:
            results=provider(query, limit)
        except Exception as exc:
            log.warning("search_web provider=%s failed: %s", name, exc)
            errors.append(f"{name}: {exc}")
            continue
        if results:
            log.info("search_web provider=%s results=%d", name, len(results))
            return results
        log.info("search_web provider=%s returned no results", name)
    if len(errors)==len(PROVIDERS):
        raise RuntimeError("all search providers failed: " + "; ".join(errors))
    return []

