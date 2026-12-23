import asyncio
import json
import re
import sys
import urllib.parse
import urllib.robotparser

from playwright.async_api import async_playwright

shard, total = int(sys.argv[1]), int(sys.argv[2])
cfg = json.load(open("in.json"))
follow, page_rx, label = (re.compile(cfg[k], re.I) for k in ("follow", "page", "label"))
clean = lambda t: re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email]", re.sub(r"\s+", " ", t or "").strip())


async def allowed(ctx, url):
    p = urllib.parse.urlsplit(url)
    rp = urllib.robotparser.RobotFileParser()
    try:
        r = await ctx.request.get(f"{p.scheme}://{p.netloc}/robots.txt", timeout=8000)
        rp.parse((await r.text()).splitlines() if r.ok else [])
    except Exception:
        return True
    return rp.can_fetch("site-text", url)


async def load(p, url):
    r = await p.goto(url, wait_until="domcontentloaded", timeout=20000)
    await p.wait_for_timeout(3500)
    text = clean(await p.inner_text("body"))
    raw = await p.eval_on_selector_all("a[href], iframe[src]", "e => e.map(x => [x.innerText || '', x.href || x.src])")
    links = []
    for t, h in raw:
        if h.startswith("http") and h not in [x[1] for x in links] and (follow.search(h) or label.search(t)):
            links.append([clean(t)[:80], h])
    return r.status if r else 0, p.url, text, links[:80]


async def one(ctx, item, sem):
    async with sem:
        r = {"key": item["key"], "err": ""}
        p = await ctx.new_page()
        try:
            if not await allowed(ctx, item["url"]):
                return {**r, "err": "robots"}
            s, u, text, links = await load(p, item["url"])
            if s >= 400:
                return {**r, "err": f"HTTP {s}"}
            meta = await p.eval_on_selector_all("meta[name=description]", "e => e.map(x => x.content)")
            r.update(final=u, title=(await p.title())[:200], meta=clean(meta[0]) if meta else "", home=text[:4000], links=[h for _, h in links])
            nxt = next((h for t, h in links if page_rx.search(h) or label.search(t)), None)
            if nxt:
                r["page_url"] = nxt
                if await allowed(ctx, nxt):
                    s, _, text, more = await load(p, nxt)
                    r.update(page=text[:9000], page_links=[h for _, h in more], page_err=f"HTTP {s}" if s >= 400 else "")
                else:
                    r["page_err"] = "robots"
        except Exception as e:
            r["err" if "home" not in r else "page_err"] = type(e).__name__
        finally:
            await p.close()
        return r


async def main():
    items = cfg["items"][shard::total]
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        ctx = await b.new_context()
        sem = asyncio.Semaphore(5)
        rows = await asyncio.gather(*(asyncio.wait_for(one(ctx, i, sem), 1500) for i in items), return_exceptions=True)
        await b.close()
    rows = [r if isinstance(r, dict) else {"key": i["key"], "err": "timeout"} for r, i in zip(rows, items)]
    json.dump(rows, open("out.json", "w"), ensure_ascii=False)
    print(len(rows), sum(1 for r in rows if not r["err"]), sum(1 for r in rows if r.get("page")))


asyncio.run(main())
