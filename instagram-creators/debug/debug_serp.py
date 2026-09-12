"""
Diagnostic: how many results does each query SHAPE actually return, and do our
selectors see them? Run this whenever discovery yields zero rows — it separates
"the query is too narrow" from "the selectors broke".
"""
from __future__ import annotations

import asyncio
import sys
from urllib.parse import quote_plus

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.async_api import async_playwright
from browser_utils import human_delay, launch_hardened_context
from discover import _read_results, handle_from_url

SHAPES = [
    'site:instagram.com "Followers" "on Instagram" "gmail.com" "rakhi"',
    'site:instagram.com "Followers" "gmail.com" "rakhi"',
    'site:instagram.com "gmail.com" "rakhi"',
    'site:instagram.com "gmail.com" rakhi creator',
    'site:instagram.com "Followers" "mom of" "gmail.com"',
    'instagram "Followers" "mom of" "gmail.com" india',
    'site:instagram.com "K Followers" "gmail.com" lifestyle india',
]


async def main() -> None:
    async with async_playwright() as pw:
        ctx = await launch_hardened_context(pw)
        page = await ctx.new_page()
        for q in SHAPES:
            url = f"https://www.bing.com/search?q={quote_plus(q)}&count=20&setlang=en"
            try:
                await page.goto(url, wait_until="load", timeout=45_000)
            except Exception as exc:
                print(f"\n[FAIL] {q}\n   {type(exc).__name__}: {str(exc)[:120]}")
                continue
            await human_delay(2.0, 3.0)

            results = await _read_results(page, "bing")
            profiles = [r for r in results if handle_from_url(r[0])]
            title = await page.title()
            print(f"\n[{len(results):>2} results | {len(profiles):>2} profiles] {q}")
            print(f"   page title: {title[:70]}")
            for u, t, s in results[:3]:
                print(f"   - handle={handle_from_url(u) or '(not profile)':<20} {t[:60]}")
                print(f"     snip: {s[:110]}")
            if not results:
                body = (await page.inner_text("body"))[:300].replace("\n", " ")
                print(f"   BODY: {body}")
            await human_delay(2.0, 4.0)
        await ctx.close()


asyncio.run(main())
