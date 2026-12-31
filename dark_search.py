"""Small public-web search adapter for DARK-BOT (links only; no media ripping)."""
import re
import requests
from html.parser import HTMLParser
from urllib.parse import urlparse, parse_qs, unquote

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
                self.items.append({"title":re.sub(r"\\s+"," ",self.current["title"]).strip()[:180],"url":url})
            self.current=None
            self.capture=False

def search_web(query, limit=5):
    query=str(query or "").strip()[:250]
    if not query: return []
    response=requests.get(
        "https://html.duckduckgo.com/html/",
        params={"q":query},
        headers={"User-Agent":"Mozilla/5.0 (compatible; DARK-BOT/1.0)"},
        timeout=15,
    )
    response.raise_for_status()
    parser=ResultParser()
    parser.feed(response.text)
    unique=[]
    seen=set()
    for item in parser.items:
        if item["url"] not in seen:
            seen.add(item["url"])
            unique.append(item)
        if len(unique)>=max(1,min(int(limit),8)): break
    return unique
