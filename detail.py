import asyncio
import gzip
import json
import re
import sys
import urllib.parse
import urllib.robotparser

from playwright.async_api import async_playwright

shard, total = int(sys.argv[1]), int(sys.argv[2])
items = json.load(open("in.json"))["items"][shard::total]
MAX = 40
STRIP = re.compile(r"(?is)<(script|style|svg|noscript|template)\b.*?</\1>|<!--.*?-->")
KEEP_LD = re.compile(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>')
norm = lambda t: re.sub(r"[\W_]+", " ", (t or "").lower()).strip()
robots = {}

LINKS = """() => [...document.querySelectorAll('a[href]')].map(a => {
  let c = a, best = a.innerText || '';
  for (let i = 0; i < 4 && c.parentElement; i++) { c = c.parentElement; const t = c.innerText || ''; if (t.length > 400) break; best = t; }
  return [(a.innerText || a.getAttribute('aria-label') || '').trim(), a.href, best.trim()];
})"""


SECTIONS = r"""(titles) => {
  const norm = t => (t || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  const want = titles.map(norm).filter(Boolean);
  const own = e => { const t = norm(e.textContent); return t.length < 220 && want.some(w => t === w || (t.startsWith(w) && t.length < w.length + 60)); };
  let hits = [...document.body.querySelectorAll('*')].filter(e => !/^(script|style|option|title)$/i.test(e.tagName) && e.textContent.length < 400 && own(e));
  hits = hits.filter(e => ![...e.children].some(own) && !e.closest('nav, header nav, footer'));
  if (!hits.length) return [];
  const sig = e => e.tagName + '|' + [...e.classList].filter(c => !/active|open|select|current|\d{3,}/i.test(c)).sort().join('.');
  const count = {}; hits.forEach(e => count[sig(e)] = (count[sig(e)] || 0) + 1);
  const best = Object.keys(count).sort((a, b) => count[b] - count[a])[0];
  let peers = [...document.body.querySelectorAll(best.split('|')[0])].filter(e => sig(e) === best && norm(e.textContent).length > 2 && norm(e.textContent).length < 220);
  if (!best.split('|')[1]) { const depth = e => { let d = 0; while (e = e.parentElement) d++; return d; }; const ds = new Set(hits.map(depth)); peers = peers.filter(e => ds.has(depth(e))); }
  let root = peers[0];
  if (peers.length > 1) while (root && !peers.every(p => root.contains(p))) root = root.parentElement;
  else while (root.parentElement && root.parentElement !== document.body && root.textContent.length < peers[0].textContent.length + 400) root = root.parentElement;
  const read = (a, b) => {
    const r = document.createRange(); r.setStartAfter(a);
    if (b) r.setEndBefore(b); else r.setEndAfter(root.lastChild || root);
    const f = r.cloneContents(); f.querySelectorAll('script,style,noscript,svg,template').forEach(x => x.remove());
    const links = [...f.querySelectorAll('a[href]')].map(x => x.href);
    f.querySelectorAll('p,div,li,br,h1,h2,h3,h4,h5,h6,tr,section').forEach(x => x.append('\n'));
    const box = document.createElement('div'); box.append(f);
    return [box.textContent.replace(/[ \t]+/g, ' ').replace(/\s*\n\s*/g, '\n').trim(), links.slice(0, 5), box.innerHTML.slice(0, 60000)];
  };
  return peers.slice(0, 60).map((p, i) => { const [t, l, h] = read(p, peers[i + 1]); return {label: p.textContent.trim().slice(0, 200), text: t.slice(0, 30000), apply: l, html: h}; });
}"""


async def sections(p, titles):
    for f in p.frames[:6]:
        try:
            got = await asyncio.wait_for(f.evaluate(SECTIONS, titles), 15)
        except Exception:
            continue
        if any(len(x["text"]) >= 400 for x in got):
            return [{**x, "how": "section", "url": p.url} for x in got if len(x["text"]) >= 400]
    return []


async def allowed(ctx, url):
    p = urllib.parse.urlsplit(url)
    host = f"{p.scheme}://{p.netloc}"
    if host not in robots:
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = await ctx.request.get(host + "/robots.txt", timeout=8000)
            rp.parse((await r.text()).splitlines() if r.ok else [])
        except Exception:
            rp.parse([])
        robots[host] = rp
    return robots[host].can_fetch("site-text", url)


async def settle(p, idle=9000):
    try:
        await p.wait_for_load_state("networkidle", timeout=idle)
    except Exception:
        pass
    await p.wait_for_timeout(1200)


async def snap(p):
    html, text, links, ld = [], [], [], []
    for f in p.frames[:6]:
        try:
            h = await asyncio.wait_for(f.content(), 10)
            text.append(await f.inner_text("body", timeout=4000))
            links += await asyncio.wait_for(f.evaluate(LINKS), 10)
            ld += KEEP_LD.findall(h)
            html.append(STRIP.sub(" ", h))
        except Exception:
            continue
    return {"url": p.url, "title": await p.title(), "html": "\n".join(html)[:900000], "text": "\n".join(text)[:120000], "links": links[:600], "ld": ld[:20]}


async def open_all(p):
    for _ in range(6):
        await p.mouse.wheel(0, 8000)
        await p.wait_for_timeout(700)
        b = p.get_by_role("button", name=re.compile(r"^\s*(load|show|view|see) (more|all)\b", re.I)).first
        try:
            if not await b.is_visible():
                break
            await b.click(timeout=2500)
            await settle(p, 4000)
        except Exception:
            break


def shape(url):
    p = urllib.parse.urlsplit(url)
    path = p.path.rstrip("/")
    return p.netloc, path.rsplit("/", 1)[0], path.count("/"), tuple(sorted(k for k, _ in urllib.parse.parse_qsl(p.query)))


def pick(page, titles):
    want = [norm(t) for t in titles if norm(t)]
    base = page["url"].split("#")[0].rstrip("/")
    links = [(t, h.split("#")[0], c) for t, h, c in page["links"] if h.startswith("http") and h.split("#")[0].rstrip("/") != base]
    hit = {}
    for t, h, c in links:
        a, b = norm(t), norm(c)
        m = [w for w in want if w and (w in a or a and a in w and len(a) > 8)] or [w for w in want if w in b]
        if len(set(m)) == 1 or m and any(w in a for w in m):
            hit.setdefault(h, t or c)
    shapes = {}
    for h in hit:
        shapes[shape(h)] = shapes.get(shape(h), 0) + 1
    good = {s for s, n in shapes.items() if n >= 2 or len(hit) == 1 or n == len(hit)}
    out = {h: [t, "seen"] for h, t in hit.items()}
    for t, h, c in links:
        if shape(h) in good and h not in out:
            out[h] = [t or c[:120], "same shape"]
    return out


async def by_click(ctx, url, titles):
    out = []
    for t in titles[:12]:
        p = await ctx.new_page()
        try:
            await p.goto(url, wait_until="domcontentloaded", timeout=25000)
            await settle(p)
            before = await p.inner_text("body")
            await p.get_by_text(t, exact=False).first.click(timeout=4000)
            await settle(p, 5000)
            s = await snap(p)
            if s["url"].split("#")[0] != url.split("#")[0] and not await allowed(ctx, s["url"]):
                continue
            s.update(label=t, how="click", grew=len(s["text"]) - len(before), moved=s["url"] != url)
            s.pop("links")
            cut = [x for x in await sections(p, [t]) if norm(t) in norm(x["label"])]
            if cut and not s["moved"]:
                s.update(text=cut[0]["text"], html=cut[0]["html"], grew=len(cut[0]["text"]))
            out.append(s)
        except Exception as e:
            out.append({"label": t, "how": "click", "err": type(e).__name__})
        finally:
            await p.close()
    return out


async def one(b, item, sem):
    async with sem:
        r = {"key": item["key"], "err": "", "roles": []}
        ctx = await b.new_context(locale="en-US")
        p = await ctx.new_page()
        try:
            if not await allowed(ctx, item["url"]):
                return {**r, "err": "robots"}
            q = await p.goto(item["url"], wait_until="domcontentloaded", timeout=30000)
            if q and q.status >= 400:
                return {**r, "err": f"HTTP {q.status}"}
            await settle(p, 14000)
            await open_all(p)
            page = r["list"] = await snap(p)
            found = pick(page, item["titles"])
            r["found"] = len(found)
            for h, (label, how) in list(found.items())[:MAX]:
                d = {"label": label[:200], "how": how, "href": h}
                r["roles"].append(d)
                if not await allowed(ctx, h):
                    d["err"] = "robots"
                    continue
                try:
                    q = await p.goto(h, wait_until="domcontentloaded", timeout=25000)
                    await settle(p, 7000)
                    s = await snap(p)
                    s.pop("links")
                    d.update(s, status=q.status if q else 0)
                except Exception as e:
                    d["err"] = type(e).__name__
                await p.wait_for_timeout(600)
            if not any(len(x.get("text", "")) >= 700 and x.get("status", 200) < 400 for x in r["roles"]):
                if p.url != page["url"]:
                    await p.goto(page["url"], wait_until="domcontentloaded", timeout=30000)
                    await settle(p, 9000)
                    await open_all(p)
                cut = await sections(p, item["titles"])
                if cut:
                    r["roles"] = cut
            if not r["roles"]:
                seen = norm(page["text"])
                r["roles"] = await by_click(ctx, page["url"], [t for t in item["titles"] if norm(t) in seen])
        except Exception as e:
            r["err"] = type(e).__name__
        finally:
            await ctx.close()
        return r


async def main():
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        sem = asyncio.Semaphore(4)
        rows = await asyncio.gather(*(asyncio.wait_for(one(b, i, sem), 900) for i in items), return_exceptions=True)
        await b.close()
    rows = [r if isinstance(r, dict) else {"key": i["key"], "err": "timeout", "roles": []} for r, i in zip(rows, items)]
    with gzip.open("out.json", "wt") as f:
        json.dump(rows, f, ensure_ascii=False)
    print(len(rows), sum(not r["err"] for r in rows), sum(len(r["roles"]) for r in rows))


asyncio.run(main())
