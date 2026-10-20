"""
Google Search local-results lead scraper (supplementary source).

Google Maps + JustDial are the reliable core scrapers. This one adds coverage by
reading Google's LOCAL results tab (`google.com/search?tbm=lcl&q=...`), which
often surfaces small / new businesses that rank low on the Maps feed. It reuses
the same hardened browser (captcha handling) and writes to the SAME 23-column
incremental CSV format so everything merges cleanly.

What it captures per business: name, phone (when Google shows it), rating,
review count, address, and whether a website link is present. Businesses with a
phone and no website become HOT website-package leads. Google frequently hides
the phone in the list view, so expect a lower yield here than Maps/JustDial —
this source is additive, not a replacement.

Usage:
    py -3 google_search_scraper.py          # full run (resumes)
    py -3 google_search_scraper.py --test   # a few cities, 2 terms
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote_plus

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.async_api import async_playwright
from playwright.async_api import TimeoutError as PWTimeout

from browser_utils import human_delay, launch_hardened_context, pause_if_captcha
from lead_writer import LeadWriter, dedupe_csv_in_place
from scraper import CITY_STATE, NORTH_INDIA_CITIES, SEARCH_TERMS

OUTPUT_CSV    = Path("google_search_leads.csv")
PROGRESS_FILE = Path("gs_progress.json")
TARGET_LEADS  = 400

_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?([6-9]\d{4}[\s\-]?\d{5})")
_RATING_RE = re.compile(r"(\d\.\d)\s*\(([\d,]+)\)")


# ── PROGRESS ──────────────────────────────────────────────────────────────────

def load_progress() -> tuple[set, set]:
    done: set[str] = set()
    seen: set[str] = set()
    if PROGRESS_FILE.exists():
        data = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
        done = set(data.get("done_combos", []))
        seen = set(data.get("seen_names", []))
    return done, seen


def save_progress(done: set, seen: set) -> None:
    PROGRESS_FILE.write_text(
        json.dumps({"done_combos": sorted(done), "seen_names": sorted(seen)},
                   indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _normalise_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    return digits if re.match(r"[6-9]\d{9}$", digits) else ""


# ── PAGE SCRAPING ─────────────────────────────────────────────────────────────

async def scrape_local_page(page, query: str, city: str, term: str,
                            writer: LeadWriter, seen_names: set,
                            target: int) -> int:
    """Scrape one Google local-results page, appending each new lead immediately."""
    url = f"https://www.google.com/search?tbm=lcl&hl=en&q={quote_plus(query)}"
    added = 0
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await human_delay(1.8)
        await pause_if_captcha(page, "Google Search")

        # Accept consent dialog if present
        for sel in ['button[aria-label="Accept all"]', 'button:has-text("Accept all")']:
            try:
                if await page.locator(sel).first.is_visible(timeout=1200):
                    await page.locator(sel).first.click()
                    await human_delay(0.8)
                    break
            except Exception:
                pass

        # Local-result cards. Google's class names shift, so try a few.
        cards = page.locator('div.rllt__details')
        count = await cards.count()
        if count == 0:
            cards = page.locator('div[jsname="GZq3Ke"], div.VkpGBb')
            count = await cards.count()

        print(f"  {count} local results")

        for i in range(count):
            if writer.written >= target:
                break
            card = cards.nth(i)
            try:
                raw = (await card.text_content(timeout=1500) or "").strip()
                if not raw:
                    continue

                # First non-empty line is the business name.
                lines = [ln.strip() for ln in re.split(r"[\r\n]+", raw) if ln.strip()]
                name = lines[0] if lines else ""
                if not name:
                    continue
                key = name.lower().strip()
                if key in seen_names:
                    continue

                rating = reviews = ""
                rm = _RATING_RE.search(raw)
                if rm:
                    rating  = rm.group(1)
                    reviews = rm.group(2).replace(",", "")

                pm = _PHONE_RE.search(raw)
                phone = _normalise_phone(pm.group(0)) if pm else ""

                # Website present? A website button links off-Google.
                website = ""
                try:
                    wl = card.locator(
                        'a[href^="http"]:not([href*="google."]):not([href*="/search"])'
                    ).first
                    if await wl.count():
                        website = (await wl.get_attribute("href") or "").strip()
                except Exception:
                    pass

                # Address: a middle line that isn't the rating/phone/category.
                address = ""
                for ln in lines[1:]:
                    if _RATING_RE.search(ln) or _PHONE_RE.search(ln):
                        continue
                    if any(ch.isdigit() for ch in ln) or "," in ln:
                        address = ln
                        break

                lead = dict(
                    name=name,
                    phone=phone,
                    address=f"{address}, {city}" if address else city,
                    city=city,
                    website=website,
                    rating=rating,
                    review_count=reviews,
                    gmb_facebook="",
                    gmb_instagram="",
                    query=term,
                    source="google_search",
                    _seo={},
                )

                seen_names.add(key)
                wrote = writer.append(lead)
                mark = "+" if wrote else "-(no phone, skipped)"
                if wrote:
                    added += 1
                print(f"  {mark} {name} | {phone or 'no phone'} | {'has site' if website else 'no site'}")
                await human_delay(0.7)

            except Exception:
                continue

    except PWTimeout:
        print("  timed out")
    except Exception as e:
        print(f"  Page error: {e}")

    return added


# ── MAIN ──────────────────────────────────────────────────────────────────────

async def scrape_all(cities: list[str], terms: list[str], target: int,
                     writer: LeadWriter) -> None:
    done, seen_names = load_progress()
    print(f"Google Search: {writer.written} leads in CSV, {len(done)} combos done\n")

    async with async_playwright() as pw:
        ctx = await launch_hardened_context(pw)
        page = await ctx.new_page()

        for city in cities:
            if writer.written >= target:
                break
            for term in terms:
                combo = f"{city}|{term}"
                if combo in done:
                    continue
                if writer.written >= target:
                    break

                state = CITY_STATE.get(city, "")
                query = f"{term} in {city}, {state}" if state else f"{term} in {city}"
                print(f"[{writer.written}/{target}] {query}")

                added = await scrape_local_page(page, query, city, term,
                                                writer, seen_names, target)
                print(f"  added {added} (CSV total: {writer.written})")

                done.add(combo)
                save_progress(done, seen_names)
                await human_delay(2.5)

        await ctx.close()


async def main(test_mode: bool = False) -> None:
    cities = ["Ahmedabad", "Morbi", "Jaipur"] if test_mode else NORTH_INDIA_CITIES
    terms  = SEARCH_TERMS[:2] if test_mode else SEARCH_TERMS
    target = 15 if test_mode else TARGET_LEADS

    with LeadWriter(OUTPUT_CSV) as writer:
        try:
            await scrape_all(cities, terms, target, writer)
        finally:
            print(f"\nSaved {writer.written} Google Search leads -> {writer.path.resolve()}")
            if writer.skipped_no_phone:
                print(f"  ({writer.skipped_no_phone} results had no phone — skipped)")
            if writer.written and writer.session_path:
                print(f"  This run's new leads -> {writer.session_path.resolve()}")

    dedupe_csv_in_place(writer.path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    try:
        asyncio.run(main(test_mode=args.test))
    except KeyboardInterrupt:
        print("\nInterrupted — leads already scraped are saved in the CSV; "
              "progress saved to gs_progress.json")
        sys.exit(130)
