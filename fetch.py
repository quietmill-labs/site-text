import html
import json
import re
import sys
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor

UA = "site-text/1.0"
shard, total = int(sys.argv[1]), int(sys.argv[2])
cfg = json.load(open("in.json"))
follow = re.compile(cfg["follow"], re.I)


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.geturl(), r.read(1500000).decode("utf8", "ignore")


def text(h):
    h = re.sub(r"(?s)<(script|style|svg|noscript)\b.*?</\1>", " ", h)
    h = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h))).strip()
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email]", h)


def allowed(url):
    p = urllib.parse.urlsplit(url)
    rp = urllib.robotparser.RobotFileParser()
    try:
        rp.parse(get(f"{p.scheme}://{p.netloc}/robots.txt")[1].splitlines())
    except Exception:
        return True
    return rp.can_fetch(UA, url)


def links(base, h):
    out = []
    for x in re.findall(r'(?:href|src)=["\']([^"\'#\s]+)', h):
        u = urllib.parse.urljoin(base, html.unescape(x))
        if u.startswith("http") and u not in out and follow.search(u):
            out.append(u)
    return out[:80]


def one(item):
    r = {"key": item["key"], "err": ""}
    try:
        if not allowed(item["url"]):
            return {**r, "err": "robots"}
        u, h = get(item["url"])
        t = re.findall(r"(?s)<title[^>]*>(.*?)</title>", h)
        m = re.findall(r'<meta[^>]+description[^>]+content=["\']([^"\']{5,300})', h)
        r.update(final=u, title=html.unescape(t[0].strip())[:200] if t else "", meta=html.unescape(m[0]) if m else "",
                 home=text(h)[:4000], links=links(u, h))
        page = next((x for x in r["links"] if re.search(cfg["page"], x, re.I)), None)
        if page:
            r["page_url"] = page
            try:
                if allowed(page):
                    pu, ph = get(page)
                    r.update(page=text(ph)[:9000], page_links=links(pu, ph))
                else:
                    r["page_err"] = "robots"
            except Exception as e:
                r["page_err"] = f"{type(e).__name__} {getattr(e, 'code', '')}".strip()
    except Exception as e:
        r["err"] = f"{type(e).__name__} {getattr(e, 'code', '')}".strip()
    return r


items = cfg["items"][shard::total]
with ThreadPoolExecutor(6) as ex:
    rows = list(ex.map(one, items))
json.dump(rows, open("out.json", "w"), ensure_ascii=False)
print(len(rows), sum(1 for r in rows if not r["err"]))
