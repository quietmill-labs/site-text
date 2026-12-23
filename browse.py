import asyncio
import json
import re
import sys
import urllib.parse
import urllib.robotparser

from playwright.async_api import async_playwright

shard, total = int(sys.argv[1]), int(sys.argv[2])
cfg = json.load(open("in.json"))
follow, page_rx, strong, weak = (re.compile(cfg[k], re.I) for k in ("follow", "page", "strong", "weak"))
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
    try:
        await p.wait_for_load_state("networkidle", timeout=12000)
    except Exception:
        pass
    await p.mouse.wheel(0, 6000)
    await p.wait_for_timeout(3500)
    parts, raw = [], []
    for f in p.frames[:8]:
        try:
            parts.append(await f.inner_text("body", timeout=4000))
            raw += await f.eval_on_selector_all("a[href], iframe[src]", "e => e.map(x => [x.innerText || '', x.href || x.src])")
        except Exception:
            continue
    text = clean(" ".join(parts))
    links, seen = [], set()
    for t, h in raw:
        if h.startswith("http") and h not in seen:
            seen.add(h)
            links.append([clean(t)[:60], h[:220]])
    return r.status if r else 0, p.url, text, links[:160]


def score(t, h):
    path = h.split("//", 1)[-1].partition("/")[2]
    return 3 * bool(strong.search(t)) + 3 * bool(page_rx.search(h)) + 2 * bool(follow.search(h)) + bool(weak.search(t) or weak.search(path))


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
            r.update(final=u, title=(await p.title())[:200], meta=clean(meta[0]) if meta else "", home=text[:9000], links=links, pages=[])
            queue, done = sorted(links, key=lambda x: -score(*x)), {u}
            while len(r["pages"]) < 3:
                nxt = next((x for x in queue if score(*x) and x[1] not in done), None)
                if not nxt:
                    break
                done.add(nxt[1])
                q = {"url": nxt[1], "label": nxt[0], "err": ""}
                r["pages"].append(q)
                if not await allowed(ctx, nxt[1]):
                    q["err"] = "robots"
                    continue
                try:
                    s, f, text, more = await load(p, nxt[1])
                    q.update(final=f, text=text[:9000], links=more, err=f"HTTP {s}" if s >= 400 else "")
                    queue = sorted(queue + [x for x in more if score(*x) >= 3], key=lambda x: -score(*x))
                except Exception as e:
                    q["err"] = type(e).__name__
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
    print(len(rows), sum(1 for r in rows if not r["err"]), sum(1 for r in rows if r.get("pages")))


asyncio.run(main())
