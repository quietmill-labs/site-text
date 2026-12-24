import gzip
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

shard, total = int(sys.argv[1]), int(sys.argv[2])
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129 Safari/537.36"}
SYSTEMS = {
    "lever": ("https://jobs.lever.co/%s", "https://api.lever.co/v0/postings/%s?mode=json"),
    "recruitee": ("https://%s.recruitee.com/", "https://%s.recruitee.com/api/offers/"),
    "breezy": ("https://%s.breezy.hr/", "https://%s.breezy.hr/json"),
    "teamtailor": ("https://%s.teamtailor.com/", "https://%s.teamtailor.com/jobs.rss"),
}


def root(u):
    return re.sub(r"^www\d?\.", "", re.sub(r"^https?://", "", u.strip().lower()).split("/")[0].split("?")[0])


def get(u):
    time.sleep(1)
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20) as r:
            return r.status, r.read(4000000).decode("utf-8", "ignore").replace("\\/", "/"), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, "", u
    except Exception:
        return 0, "", u


def main():
    names = list(SYSTEMS)
    rows = []
    if shard < 2 * len(names):
        name = names[shard % len(names)]
        page, feed = SYSTEMS[name]
        items = json.load(open("in.json"))["items"][shard // len(names)::2]
        refused = 0
        for i in items:
            row = {"key": i["key"], "system": name, "tried": [], "hits": []}
            rows.append(row)
            if refused >= 3:
                row["err"] = "refused"
                continue
            for t in i["tokens"]:
                code, text, url = get(page % t)
                row["tried"].append([t, code])
                refused = refused + 1 if code in (403, 429) or code >= 500 else 0
                if refused:
                    time.sleep(20)
                    if refused >= 3:
                        break
                    continue
                if code != 200 or root(url) in ("recruitee.com", "breezy.hr", "teamtailor.com"):
                    continue
                hosts = {root(h) for h in re.findall(r"https?://[A-Za-z0-9.-]+\.[a-z]{2,}", text)}
                same = any(h == i["domain"] or h.endswith("." + i["domain"]) for h in hosts)
                hit = {"token": t, "url": url, "same": same, "title": (re.findall(r"(?is)<title[^>]*>(.*?)</title>", text) or [""])[0].strip()[:150]}
                if same:
                    c, body, _ = get(feed % t)
                    hit["feed"] = [c, body[:1500000]]
                row["hits"].append(hit)
                if same:
                    break
    with gzip.open("out.json", "wt") as f:
        json.dump(rows, f, ensure_ascii=False)
    print(len(rows), sum(bool(r["tried"]) for r in rows), sum(h["same"] for r in rows for h in r["hits"]))


main()
