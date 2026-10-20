"""
Shared Playwright hardening for all scrapers — reduces captchas / "unusual
traffic" blocks from Google and JustDial without any paid proxy service (₹0).

Techniques (all free):
  1. Persistent browser profile (cookies/session warm up across runs, so Google
     stops treating each run as a brand-new suspicious visitor).
  2. Real installed Chrome (channel="chrome") when available, else bundled Chromium.
  3. A small stealth init script that hides the automation fingerprints most
     bot-detectors check (navigator.webdriver, languages, plugins).
  4. Human-like jittered delays.
  5. A captcha detector: when a challenge appears, the run PAUSES so you can solve
     it in the visible browser, then continues — nothing already scraped is lost.
"""

from __future__ import annotations

import asyncio
import random
import sys
from pathlib import Path

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)

# Shared warmed-up browser profile lives next to the scripts.
USER_DATA_DIR = Path("browser_profile")

# Injected before any page script runs — masks common automation tells.
_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-IN', 'en', 'hi']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = window.chrome || { runtime: {} };
const _q = window.navigator.permissions && window.navigator.permissions.query;
if (_q) {
  window.navigator.permissions.query = (p) =>
    p && p.name === 'notifications'
      ? Promise.resolve({ state: Notification.permission })
      : _q(p);
}
"""

# Text that signals a bot-check / block page.
_CAPTCHA_MARKERS = [
    "unusual traffic",
    "not a robot",
    "recaptcha",
    "/sorry/",
    "captcha",
    "verify you are human",
    "detected unusual activity",
]


async def launch_hardened_context(pw):
    """
    Launch a persistent, stealthed browser context. Returns the BrowserContext
    (persistent contexts have no separate Browser object — close the context).
    """
    launch_kwargs = dict(
        user_data_dir=str(USER_DATA_DIR),
        headless=False,
        args=["--no-sandbox", "--disable-dev-shm-usage",
              "--disable-blink-features=AutomationControlled"],
        user_agent=BROWSER_UA,
        viewport={"width": 1280, "height": 900},
        locale="en-IN",
    )

    # Prefer real Chrome (a genuine build looks far less like automation than
    # the bundled Chromium), fall back to Chromium if Chrome isn't installed.
    try:
        ctx = await pw.chromium.launch_persistent_context(channel="chrome", **launch_kwargs)
    except Exception:
        ctx = await pw.chromium.launch_persistent_context(**launch_kwargs)

    await ctx.add_init_script(_STEALTH_JS)
    return ctx


async def human_delay(base: float, jitter: float = 0.6) -> None:
    """Sleep for base seconds +/- a random human-like jitter."""
    await asyncio.sleep(max(0.2, base + random.uniform(-jitter, jitter)))


async def _looks_like_captcha(page) -> bool:
    url = (page.url or "").lower()
    if "/sorry/" in url or "captcha" in url:
        return True
    try:
        body = (await page.content()).lower()
    except Exception:
        return False
    return any(marker in body for marker in _CAPTCHA_MARKERS)


async def pause_if_captcha(page, source: str = "the site") -> bool:
    """
    If the current page is a captcha / block page, pause and let the user solve
    it in the visible browser, then resume. Returns True if a captcha was
    handled. The browser is headless=False, so the user can interact directly.
    """
    if not await _looks_like_captcha(page):
        return False

    # Non-interactive run (no terminal attached): we can't wait for the user to
    # type ENTER, so don't block — warn and move on. Solve captchas by running
    # the scraper directly in a terminal window.
    if not sys.stdin or not sys.stdin.isatty():
        print(f"\n  [!] CAPTCHA / block from {source}, but this run is non-interactive.")
        print("      Skipping this step. To solve captchas, run the scraper in a terminal.")
        await human_delay(1.0)
        return True

    print("\n" + "=" * 60)
    print(f"  CAPTCHA / block detected from {source}.")
    print("  Solve it in the browser window that is open, then come back")
    print("  here and press ENTER to continue. Progress so far is already saved.")
    print("=" * 60)

    # input() blocks — run it off the event loop so Playwright stays responsive.
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, input, "  Press ENTER once solved... ")

    # Give the page a moment to settle after the challenge is cleared.
    await human_delay(2.0)
    return True
