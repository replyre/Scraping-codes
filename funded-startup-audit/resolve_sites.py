"""
STAGE 3 — find each company's own website.

WHY IT WORKS THIS WAY
---------------------
The obvious approach — scrape a search engine — turned out to be the weak one.
DuckDuckGo's HTML endpoint and Bing both now return a challenge/landing page to
scripted GETs (verified: 0 extractable results), and search for a freshly funded
startup is dominated by coverage of the funding round anyway.

So the PRIMARY resolver is direct domain guessing: startups almost always own
`<brand>.com` / `.in` / `.ai` / `.io`. Each candidate is fetched and VERIFIED by
requiring a token of the company name in the page's <title> / og:site_name /
description. Confirmed working: "GobbleCube" -> gobblecube.com (title "GobbleCube").

Only the leftovers go through a real-browser search (Bing in the hardened
Playwright context from browser_utils.py), which is slow but unblocked.

An unverified guess is never promoted to `verified` — Stage 4 auditing the wrong
site would report some news outlet's ad stack as the startup's.

Input: companies.csv   Output: companies_sites.csv
Run:   py -3 resolve_sites.py [--limit N] [--only NAME] [--no-browser]
"""

from __future__ import annotations

import argparse
import asyncio
import re
import urllib.parse

from bs4 import BeautifulSoup

from browser_utils import human_delay, launch_hardened_context, pause_if_captcha
from http_utils import fetch, polite_sleep, q
from store import HERE, CsvStore, domain_of, load_rows, log

IN_CSV = HERE / "companies.csv"
OUT = HERE / "companies_sites.csv"

FIELDNAMES = [
    "company", "website", "domain", "site_title", "resolve_status",
    "round", "amount_usd", "amount_inr", "amount_text", "funded_date",
    "investors", "geo", "confidence", "source_url", "publisher", "headline",
]

# Ordered by how likely an Indian startup is to use it.
TLDS = ["com", "in", "ai", "io", "co", "co.in", "app", "tech", "net", "org",
        "xyz", "life", "store", "shop", "club", "world", "space", "energy"]

BLOCKED = re.compile(
    r"(crunchbase|tracxn|linkedin|facebook|instagram|twitter|x\.com|youtube|"
    r"wikipedia|wikiwand|zaubacorp|tofler|indiamart|justdial|glassdoor|ambitionbox|"
    r"inc42|entrackr|yourstory|vccircle|techcrunch|economictimes|indiatimes|"
    r"livemint|moneycontrol|business-standard|financialexpress|thehindu|"
    r"cnbctv18|forbes|bloomberg|reuters|prnewswire|businesswire|medium\.com|"
    r"substack|reddit|quora|github|producthunt|angel\.co|wellfound|"
    r"play\.google|apps\.apple|duckduckgo|bing\.com|google\.|amazon\.|"
    r"startupindia|pitchbook|owler|zoominfo|rocketreach|leadiq|apollo\.io|"
    r"news18|ndtv|firstpost|scroll\.in|theprint|entrepreneur\.com|"
    r"prlog|openpr|globenewswire|einpresswire|issuu|slideshare|scribd|"
    r"godaddy|namecheap|sedo|hugedomains|afternic|bigrock|dan\.com)", re.I)

STOP_TOKENS = {"the", "and", "inc", "ltd", "pvt", "private", "limited", "llp",
               "labs", "technologies", "technology", "india", "global", "group",
               "solutions", "services", "ventures", "company"}


def name_tokens(company: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", company.lower())
    keep = [t for t in toks if len(t) >= 3 and t not in STOP_TOKENS]
    return keep or toks


def slug_variants(company: str) -> list[str]:
    """
    Candidate second-level labels for a brand name, best guess first.
      "Aule Space"   -> aulespace, aule-space, aule
      "Satark AI"    -> satarkai, satark-ai, satark
      "Multibagg AI" -> multibaggai, multibagg-ai, multibagg
    """
    toks = re.findall(r"[a-z0-9]+", company.lower())
    toks = [t for t in toks if t not in STOP_TOKENS] or toks
    if not toks:
        return []
    out = ["".join(toks)]
    if len(toks) > 1:
        out.append("-".join(toks))
        # Brands whose last token is a suffix-ish word are often just the first word.
        if toks[-1] in ("ai", "app", "io", "hq", "labs", "tech", "space", "health"):
            out.append("".join(toks[:-1]))
        else:
            out.append(toks[0])
    seen, uniq = set(), []
    for s in out:
        if len(s) >= 3 and s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


def verify(url: str, company: str) -> tuple[bool, str]:
    """Fetch a candidate and require the brand name in its own metadata."""
    html = fetch(url, timeout=12, retries=0)
    if not html:
        return False, ""
    soup = BeautifulSoup(html, "lxml")
    title = re.sub(r"\s+", " ", soup.title.get_text(" ").strip())[:150] if soup.title else ""

    hay = title.lower()
    for prop in ("og:site_name", "og:title", "application-name"):
        el = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        if el and el.get("content"):
            hay += " " + el["content"].lower()
    desc = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    if desc and desc.get("content"):
        hay += " " + desc["content"].lower()

    # Parked / for-sale pages match nothing useful — reject them explicitly.
    if re.search(r"(domain (is )?for sale|buy this domain|parked (free|domain)|"
                 r"under construction|coming soon\s*$)", hay, re.I):
        return False, title

    toks = name_tokens(company)
    hits = sum(1 for t in toks if t in hay)
    need = 1 if len(toks) == 1 else 2
    return hits >= min(need, len(toks)), title


def resolve_by_guess(company: str) -> dict | None:
    """Try <slug>.<tld> combinations. Returns None if nothing verified."""
    for slug in slug_variants(company):
        for tld in TLDS:
            dom = f"{slug}.{tld}"
            if BLOCKED.search(dom):
                continue
            ok, title = verify(f"https://{dom}", company)
            if ok:
                return {"website": f"https://{dom}", "domain": dom,
                        "site_title": title, "resolve_status": "verified_domain_guess"}
    return None


# ── BROWSER FALLBACK ────────────────────────────────────────────────────────


async def resolve_by_browser(page, company: str) -> dict | None:
    """Search Bing in a real browser and verify the first plausible result."""
    url = f"https://www.bing.com/search?q={q(f'{company} startup official website')}"
    try:
        await page.goto(url, timeout=45000, wait_until="domcontentloaded")
        await pause_if_captcha(page, "Bing")
        await human_delay(1.4)
        hrefs = await page.eval_on_selector_all(
            "li.b_algo h2 a, h2 a", "els => els.map(e => e.href)")
    except Exception:
        return None

    tried: set[str] = set()
    for href in hrefs[:12]:
        dom = domain_of(href)
        if not dom or dom in tried or BLOCKED.search(dom):
            continue
        tried.add(dom)
        ok, title = verify(f"https://{dom}", company)
        if ok:
            return {"website": f"https://{dom}", "domain": dom, "site_title": title,
                    "resolve_status": "verified_browser_search"}
    return None


async def run(args) -> None:
    rows = load_rows(IN_CSV)
    if not rows:
        log(f"No input — run extract_companies.py first ({IN_CSV.name} is empty).")
        return
    if args.only:
        rows = [r for r in rows if args.only.lower() in r["company"].lower()]

    log(f"STAGE 3 — resolving websites for {len(rows)} company(ies)")
    store = CsvStore(OUT, FIELDNAMES, key_field="company")
    log(f"  {len(store._keys)} already resolved — skipped")
    log("  method: domain guessing first, real-browser search for leftovers\n")

    stats: dict[str, int] = {}
    pw = ctx = page = None
    try:
        for i, row in enumerate(rows, 1):
            if store.done(row["company"]):
                continue

            res = resolve_by_guess(row["company"])

            if res is None and not args.no_browser:
                if page is None:
                    from playwright.async_api import async_playwright
                    pw = await async_playwright().start()
                    ctx = await launch_hardened_context(pw)
                    page = await ctx.new_page()
                res = await resolve_by_browser(page, row["company"])
                await human_delay(2.0)

            if res is None:
                res = {"website": "", "domain": "", "site_title": "",
                       "resolve_status": "not_found"}

            out = dict(row)
            out.update(res)
            store.append(out)          # on disk before the next lookup starts
            stats[res["resolve_status"]] = stats.get(res["resolve_status"], 0) + 1
            log(f"  [{i}/{len(rows)}] {row['company'][:30]:30} -> "
                f"{res['domain'] or '(none)':30} {res['resolve_status']}")

            if args.limit and store.written >= args.limit:
                log(f"  limit reached ({args.limit})")
                break
            polite_sleep(0.6)
    except KeyboardInterrupt:
        log("\n  interrupted — resolved rows are already saved")
    finally:
        store.close()
        if ctx is not None:
            try:
                await ctx.close()
            except Exception:
                pass
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass

    log(f"\nDone -> {OUT.name}")
    for k, v in sorted(stats.items()):
        log(f"  {k}: {v}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--only", default=None)
    ap.add_argument("--no-browser", action="store_true",
                    help="domain guessing only — fast, no Playwright")
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()
