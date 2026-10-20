"""
JustDial North-India Lead Scraper — Playwright with phone-modal interception.

JustDial does NOT show phone numbers in the listing HTML. When you click the
'Get Phone' button, it fires an internal API call and shows a modal. This
scraper:
  1. Loads each JustDial category+city search page
  2. For every listing card, clicks the phone button
  3. Intercepts the XHR/fetch response that contains the actual number
  4. Falls back to scraping the modal UI if the API interception misses
  5. Writes each lead to justdial_leads.csv IMMEDIATELY via lead_writer.LeadWriter
     (same 23-column format as gujarat_leads.csv, so files merge cleanly).

Kill the run at any point and every lead scraped so far is already on disk.

Usage:
    py -3 justdial_scraper.py          # full run (resumes from jd_progress.json)
    py -3 justdial_scraper.py --test   # 1 city, 1 category, few results
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

from playwright.async_api import async_playwright

from browser_utils import human_delay, launch_hardened_context, pause_if_captcha
from lead_writer import LeadWriter, dedupe_csv_in_place
# Reuse the single source of truth for the North India city list (Gujarat-first).
from scraper import NORTH_INDIA_CITIES

# ── CONFIG ────────────────────────────────────────────────────────────────────

CITIES = NORTH_INDIA_CITIES

# JustDial URL slug -> category label (matches scraper.py SEARCH_TERMS groups).
JD_CATEGORIES = [
    # Interior & contractors
    ("Interior-Designers",        "interior designer"),
    ("False-Ceiling-Contractors", "false ceiling contractor"),
    ("Interior-Decorators",       "interior decorator"),
    ("Architects",                "architect"),
    ("Building-Contractors",      "builder contractor"),
    # Retail & lifestyle
    ("Boutiques",                 "boutique"),
    ("Beauty-Parlours",           "beauty parlour"),
    ("Gyms",                      "gym"),
    ("Cafe",                      "cafe"),
    ("Cake-Shops",                "bakery"),
    # Local services & pro
    ("Dentists",                  "dental clinic"),
    ("Tutorials",                 "coaching classes"),
    ("Real-Estate-Agents",        "real estate agent"),
    ("Wedding-Decorators",        "wedding decorator"),
    ("Photographers",             "photographer"),
]

OUTPUT_CSV    = Path("justdial_leads.csv")
PROGRESS_FILE = Path("jd_progress.json")
PAGES_PER_CAT = 3       # JustDial shows ~10 listings per page
TARGET_LEADS  = 400

# ── PROGRESS ──────────────────────────────────────────────────────────────────

def load_progress() -> tuple[set, set]:
    done: set[str] = set()
    seen: set[str] = set()
    if PROGRESS_FILE.exists():
        data = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
        done = set(data.get("done_combos", []))
        seen = set(data.get("seen_names", []))
        for lead in data.get("leads", []):
            name = (lead.get("name") or "").lower().strip()
            if name:
                seen.add(name)
    return done, seen


def save_progress(done: set, seen: set) -> None:
    PROGRESS_FILE.write_text(
        json.dumps({"done_combos": sorted(done), "seen_names": sorted(seen)},
                   indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


# ── PHONE EXTRACTION ──────────────────────────────────────────────────────────

def _clean_phone(raw: str) -> str:
    digits = re.sub(r"[^\d+]", "", raw)
    m = re.search(r"(?:\+?91)?([6-9]\d{9})", digits)
    return m.group(0) if m else raw.strip()[:20]


async def get_phone_from_card(page, card) -> str:
    """
    Click the JustDial phone button on a listing card.
      1. Listen for XHR/fetch that carries the phone in response JSON
      2. After click, wait for network response
      3. Fallback: read phone from the modal UI element
    """
    captured: list[str] = []

    async def on_response(response):
        url = response.url
        if any(kw in url for kw in ["getcontact", "get_contact", "getphone",
                                     "callnow", "nphone", "contact_info"]):
            try:
                body = await response.text()
                m = re.search(r"([6-9]\d{9})", body)
                if m:
                    captured.append(m.group(1))
            except Exception:
                pass
        elif response.headers.get("content-type", "").startswith("application/json"):
            try:
                data = await response.json()
                raw = ""
                if isinstance(data, dict):
                    raw = (data.get("phone") or data.get("mobile") or
                           data.get("contact") or data.get("number") or "")
                if raw:
                    m = re.search(r"([6-9]\d{9})", str(raw))
                    if m:
                        captured.append(m.group(1))
            except Exception:
                pass

    page.on("response", on_response)

    try:
        btn = card.locator(
            'a.contact-btn, a.jdicon-call, a[class*="call"], '
            'a[href^="tel:"], button[class*="phone"], '
            '.pnDiv a, a.btn-businessname-call'
        ).first
        if not await btn.is_visible(timeout=2000):
            page.remove_listener("response", on_response)
            return ""

        await btn.click()
        await asyncio.sleep(2.5)   # wait for API response + modal

        if captured:
            page.remove_listener("response", on_response)
            await _dismiss_modal(page)
            return _clean_phone(captured[0])

        phone = await _read_modal_phone(page)
        await _dismiss_modal(page)
        page.remove_listener("response", on_response)
        return phone

    except Exception:
        page.remove_listener("response", on_response)
        return ""


async def _read_modal_phone(page) -> str:
    """Try to read phone number text from whatever modal JustDial shows."""
    selectors = [
        ".modal .contact-number",
        ".contact-detail-modal span",
        ".jd-modal span.telNum",
        ".modal-body .phone",
        ".popupContentDiv span",
        "div[class*='modal'] span[class*='num']",
        "div[class*='modal'] span[class*='tel']",
        "div[class*='modal'] a[href^='tel:']",
    ]
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=800):
                text = (await el.text_content() or "").strip()
                if re.search(r"\d{5}", text):
                    return _clean_phone(text)
                href = await el.get_attribute("href") or ""
                if href.startswith("tel:"):
                    return _clean_phone(href[4:])
        except Exception:
            pass
    return ""


async def _dismiss_modal(page) -> None:
    for sel in [
        ".modal .close",
        ".modal [data-dismiss]",
        "button.close",
        ".modal-backdrop",
        'a[class*="close"]',
    ]:
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=600):
                await btn.click()
                await asyncio.sleep(0.4)
                return
        except Exception:
            pass
    try:
        await page.keyboard.press("Escape")
        await asyncio.sleep(0.3)
    except Exception:
        pass


# ── PAGE SCRAPING ─────────────────────────────────────────────────────────────

async def scrape_jd_page(page, url: str, city: str, category_label: str,
                         writer: LeadWriter, seen_names: set,
                         target: int) -> int:
    """
    Scrape one JustDial results page, writing each new lead to the CSV as it is
    found. Returns the number of cards seen on the page (0 = no more results).
    """
    cards_seen = 0
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await human_delay(2.0)
        await pause_if_captcha(page, "JustDial")

        # Dismiss cookie/login banners
        for sel in ['button:has-text("OK")', 'a:has-text("Got it")',
                    '.popup-close', '[class*="close-popup"]']:
            try:
                if await page.locator(sel).first.is_visible(timeout=800):
                    await page.locator(sel).first.click()
                    await asyncio.sleep(0.5)
            except Exception:
                pass

        cards = page.locator('li.cntanr, div.resultbox, li[class*="result"], .jdcardwrap')
        count = await cards.count()
        if count == 0:
            cards = page.locator('li[id^="sl_"]')
            count = await cards.count()

        print(f"  {count} cards on page")
        cards_seen = count

        for i in range(count):
            if writer.written >= target:
                break
            card = cards.nth(i)
            try:
                name_el = card.locator(
                    'h2, h3, .lng_cont_name, .resultbox_title_anchor, '
                    'a.title-name, span[class*="name"]'
                ).first
                name = (await name_el.text_content(timeout=2000) or "").strip()
                if not name:
                    continue
                key = name.lower().strip()
                if key in seen_names:
                    continue

                addr_el = card.locator(
                    '.resultbox_address, span.cont_fl_addr, '
                    '.locatcity, address, [class*="addr"]'
                ).first
                address = (await addr_el.text_content(timeout=1500) or "").strip()

                rat_el = card.locator(
                    'span.green-box, .resultbox_totalrate, '
                    '.rt_count, [class*="rating"]'
                ).first
                rating = (await rat_el.text_content(timeout=1000) or "").strip()
                rating = re.sub(r"[^\d.]", "", rating)[:4]

                rev_el = card.locator('[class*="review"], .ratingCount, .votes').first
                reviews_raw = (await rev_el.text_content(timeout=1000) or "").strip()
                rv_m = re.search(r"(\d[\d,]*)", reviews_raw)
                reviews = rv_m.group(1).replace(",", "") if rv_m else ""

                listing_url = ""
                link_el = card.locator('a.resultbox_title_anchor, a.title-name, h2 a').first
                href_val = await link_el.get_attribute("href", timeout=1500) or ""
                if href_val:
                    listing_url = href_val if href_val.startswith("http") else f"https://www.justdial.com{href_val}"

                phone = await get_phone_from_card(page, card)

                lead = dict(
                    name=name,
                    phone=phone,
                    address=f"{address}, {city}" if address else city,
                    city=city,
                    website="",           # JD listing is not their own website
                    jd_listing=listing_url,
                    rating=rating,
                    review_count=reviews,
                    gmb_facebook="",
                    gmb_instagram="",
                    query=category_label,
                    source="justdial",
                    _seo={},
                )

                seen_names.add(key)
                wrote = writer.append(lead)   # written to disk immediately
                mark = "+" if wrote else "-(no phone, skipped)"
                print(f"  {mark} {name} | {phone or 'no phone'}")
                await human_delay(1.2)

            except Exception:
                continue

    except Exception as e:
        print(f"  Page error: {e}")

    return cards_seen


# ── MAIN ──────────────────────────────────────────────────────────────────────

async def scrape_all(cities: list[str], categories: list[tuple],
                     pages: int, target: int, writer: LeadWriter) -> None:
    done, seen_names = load_progress()

    print(f"JustDial: {writer.written} leads in CSV, {len(done)} combos done\n")

    async with async_playwright() as pw:
        ctx = await launch_hardened_context(pw)
        page = await ctx.new_page()

        for city in cities:
            if writer.written >= target:
                break
            for jd_slug, cat_label in categories:
                combo = f"{city}|{jd_slug}"
                if combo in done:
                    continue
                if writer.written >= target:
                    break

                print(f"\n[{writer.written}/{target}] {cat_label} in {city}")

                for pg in range(1, pages + 1):
                    url = f"https://www.justdial.com/{city}/{jd_slug}"
                    if pg > 1:
                        url += f"/page-{pg}"

                    print(f"  page {pg}: {url}")
                    cards = await scrape_jd_page(page, url, city, cat_label,
                                                 writer, seen_names, target)
                    if cards == 0 or writer.written >= target:
                        break
                    await human_delay(2.0)

                done.add(combo)
                save_progress(done, seen_names)
                await human_delay(2.5)

        await ctx.close()


# ── ENTRY POINT ───────────────────────────────────────────────────────────────

async def main(test_mode: bool = False) -> None:
    cities     = CITIES[:1]        if test_mode else CITIES
    categories = JD_CATEGORIES[:1] if test_mode else JD_CATEGORIES
    pages      = 1                 if test_mode else PAGES_PER_CAT
    target     = 5                 if test_mode else TARGET_LEADS

    with LeadWriter(OUTPUT_CSV) as writer:
        try:
            await scrape_all(cities, categories, pages, target, writer)
        finally:
            print(f"\nSaved {writer.written} JustDial leads -> {writer.path.resolve()}")
            if writer.skipped_no_phone:
                print(f"  ({writer.skipped_no_phone} listings had no phone — skipped)")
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
              "progress saved to jd_progress.json")
        sys.exit(130)
