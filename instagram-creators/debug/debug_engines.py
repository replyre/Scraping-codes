"""
Diagnostic: which search engine actually HONOURS `site:instagram.com`?

Bing was found to silently ignore the operator (it returns gmail.com and
Wikipedia for `site:instagram.com "gmail.com" "rakhi"`), which makes it useless
for profile discovery. This script scores each candidate engine on the only
metric that matters: how many Instagram PROFILE urls come back.
"""
from __future__ import annotations

import asyncio
import sys
from urllib.parse import quote_plus

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.async_api import async_playwright
from browser_utils import human_delay, launch_hardened_context
from discover import handle_from_url

QUERY = 'site:instagram.com "gmail.com" "mom of" india'

ENGINES = {
    "google":     "https://www.google.com/search?q={q}&num=20&hl=en",
    "ddg_html":   "https://html.duckduckgo.com/html/?q={q}",
    "ddg_lite":   "https://lite.duckduckgo.com/lite/?q={q}",
    "startpage":  "https://www.startpage.com/sp/search?query={q}",
    "mojeek":     "https://www.mojeek.com/search?q={q}",
    "brave":      "https://search.brave.com/search?q={q}",
}

# Every engine: grab all anchors + their nearest text block. Deliberately
# selector-agnostic so one engine's markup change can't produce a false zero.
GENERIC_JS = """() =>
    Array.from(document.querySelectorAll('a[href]')).map(a => {
        const block = a.closest('li, article, div.result, div[data-hveid], tr') || a.parentElement;
        return [a.href, a.innerText || '', block ? block.innerText : ''];
    }).filter(r => r[0] && r[0].includes('instagram.com'))
"""


async def main() -> None:
    async with async_playwright() as pw:
        ctx = await launch_hardened_context(pw)
        page = await ctx.new_page()
        for name, tpl in ENGINES.items():
            url = tpl.format(q=quote_plus(QUERY))
            try:
                await page.goto(url, wait_until="load", timeout=45_000)
            except Exception as exc:
                print(f"\n[{name:<10}] NAV FAIL {type(exc).__name__}")
                continue
            await human_delay(2.0, 3.5)
            try:
                links = await page.evaluate(GENERIC_JS)
            except Exception as exc:
                print(f"\n[{name:<10}] EVAL FAIL {type(exc).__name__}")
                continue

            handles = {}
            for href, text, block in links:
                h = handle_from_url(href)
                if h and h not in handles:
                    handles[h] = block[:120].replace("\n", " ")

            print(f"\n[{name:<10}] {len(links):>3} instagram links -> "
                  f"{len(handles):>2} unique profiles")
            for h, blk in list(handles.items())[:5]:
                print(f"    @{h:<24} {blk}")
            if not handles:
                body = (await page.inner_text("body"))[:200].replace("\n", " ")
                print(f"    BODY: {body}")
            await human_delay(2.5, 4.5)
        await ctx.close()


asyncio.run(main())
