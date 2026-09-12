"""
One-time Instagram login so Stage 2 can read exact follower counts + bio emails.

Opens the same persistent browser profile the scrapers use, parks on the login
page, and waits. Log in by hand (2FA included), then press Enter here. The
`sessionid` cookie is saved into browser_profile/ and every later `enrich.py`
run picks it up automatically.

Nothing is typed for you and no credentials are stored by this script — the
cookie lives only in the local Chrome profile folder.

Usage:
    py -3 login.py          # log in
    py -3 login.py --check  # just report whether a session already exists
"""

from __future__ import annotations

import argparse
import asyncio
import sys

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.async_api import async_playwright

from browser_utils import launch_hardened_context


async def run(check_only: bool) -> None:
    async with async_playwright() as pw:
        context = await launch_hardened_context(pw)
        page = await context.new_page()
        await page.goto("https://www.instagram.com/", wait_until="domcontentloaded")

        cookies = await context.cookies("https://www.instagram.com")
        have = any(c["name"] == "sessionid" and c.get("value") for c in cookies)

        if check_only:
            print("session: PRESENT — enrich.py will use the profile API"
                  if have else
                  "session: MISSING — run `py -3 login.py` to log in")
            await context.close()
            return

        if have:
            print("A session already exists. Close the window, or log in as a "
                  "different account and press Enter to overwrite it.")
        else:
            print("Log into Instagram in the browser window that just opened.")

        print("\nWhen your feed has loaded, come back here and press Enter...")
        await asyncio.get_event_loop().run_in_executor(None, sys.stdin.readline)

        cookies = await context.cookies("https://www.instagram.com")
        if any(c["name"] == "sessionid" and c.get("value") for c in cookies):
            print("session saved. `py -3 enrich.py` will now use the profile API.")
        else:
            print("! no sessionid cookie found — login did not complete. "
                  "Try again, and make sure the feed actually loaded.")

        await context.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true",
                   help="only report whether a session exists")
    asyncio.run(run(p.parse_args().check))
