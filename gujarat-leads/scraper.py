"""
North India Local-Business Lead Scraper  (Google Maps)
Playwright Google Maps -> incremental CSV with Digital Presence Score.

Targets NEW / low-web-presence businesses so they can be sold a website.
Priority order of regions: Gujarat -> Rajasthan -> UP + Uttarakhand -> Delhi NCR.

Key design (vs the old version):
- INCREMENTAL CSV: each lead is enriched (SEO + phone) and written to the CSV
  the moment it is scraped, via lead_writer.LeadWriter. Kill the run at any point
  and every lead scraped so far is already on disk — no more all-or-nothing final
  write, no more lost leads on a crash.
- Captcha hardening via browser_utils (persistent profile, stealth, human pacing,
  pause-to-solve).
- Instagram-only-no-website businesses are flagged the hottest leads (scored in
  lead_writer.presence_score / lead_rank).

Usage:
    py -3 scraper.py           # full run (resumes from progress.json)
    py -3 scraper.py --test    # a few cities, 2 terms, fast
    py -3 scraper.py --limit 100
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote_plus

# Fix Windows console encoding so business names with special chars don't crash
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import requests
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright
from playwright.async_api import TimeoutError as PWTimeout

from browser_utils import (BROWSER_UA, human_delay, launch_hardened_context,
                           pause_if_captcha)
from lead_writer import (MAX_NEW_REVIEWS, LeadWriter, business_stage,
                         dedupe_csv_in_place, lead_rank, presence_score)

# ── CONFIG ────────────────────────────────────────────────────────────────────
# Cities are grouped by region and concatenated in PRIORITY ORDER: the scraper
# works Gujarat first, then Rajasthan, then UP + Uttarakhand, then Delhi NCR.

GUJARAT_CITIES = [
    "Ahmedabad", "Surat", "Vadodara", "Rajkot", "Gandhinagar",
    "Bhavnagar", "Jamnagar", "Junagadh", "Anand", "Mehsana",
    "Morbi", "Bharuch", "Valsad", "Navsari", "Patan",
    "Bhuj", "Amreli", "Porbandar", "Surendranagar", "Botad",
    "Nadiad", "Palanpur", "Godhra", "Ankleshwar",
]

RAJASTHAN_CITIES = [
    "Jaipur", "Jodhpur", "Udaipur", "Kota", "Ajmer",
    "Bikaner", "Bhilwara", "Alwar", "Sikar", "Sri Ganganagar",
]

UP_UK_CITIES = [
    # Uttar Pradesh
    "Lucknow", "Kanpur", "Agra", "Varanasi", "Meerut",
    "Prayagraj", "Ghaziabad", "Bareilly", "Moradabad", "Gorakhpur",
    # Uttarakhand
    "Dehradun", "Haridwar", "Rishikesh", "Haldwani", "Roorkee",
]

DELHI_NCR_CITIES = [
    "Delhi", "Gurgaon", "Noida", "Faridabad", "Greater Noida", "Ghaziabad",
]

# Priority-ordered master list (Gujarat first), de-duplicated so a city that
# appears in two region lists (e.g. Ghaziabad) is only scraped once.
NORTH_INDIA_CITIES = list(dict.fromkeys(
    GUJARAT_CITIES + RAJASTHAN_CITIES + UP_UK_CITIES + DELHI_NCR_CITIES
))

# Named region groups so a run can target one region (e.g. --region gujarat).
REGION_GROUPS = {
    "gujarat":   GUJARAT_CITIES,
    "rajasthan": RAJASTHAN_CITIES,
    "upuk":      UP_UK_CITIES,
    "ncr":       DELHI_NCR_CITIES,
    "all":       NORTH_INDIA_CITIES,
}

# Correct state per city so the Maps query is precise (avoids cross-state noise).
# Cities not listed here fall back to no state suffix.
CITY_STATE = {
    **{c: "Gujarat"       for c in GUJARAT_CITIES},
    **{c: "Rajasthan"     for c in RAJASTHAN_CITIES},
    **{c: "Uttar Pradesh" for c in UP_UK_CITIES},
    # Uttarakhand overrides (subset of UP_UK_CITIES)
    "Dehradun": "Uttarakhand", "Haridwar": "Uttarakhand",
    "Rishikesh": "Uttarakhand", "Haldwani": "Uttarakhand",
    "Roorkee": "Uttarakhand",
    "Delhi": "Delhi", "Gurgaon": "Haryana", "Noida": "Uttar Pradesh",
    "Faridabad": "Haryana", "Greater Noida": "Uttar Pradesh",
    "Ghaziabad": "Uttar Pradesh",
}

# All three category groups — highest no-website rates are in retail & lifestyle.
SEARCH_TERMS = [
    # Interior & contractors (proven; sales guide already targets these)
    "interior designer",
    "false ceiling contractor",
    "POP ceiling contractor",
    "architect",
    "builder contractor",
    "interior decorator",
    "interior works contractor",
    # Retail & lifestyle (highest no-website / Instagram-first rates)
    "boutique",
    "beauty parlour",
    "gym",
    "cafe",
    "bakery",
    # Local services & pro
    "dental clinic",
    "coaching classes",
    "real estate agent",
    "wedding decorator",
    "photographer",
]

OUTPUT_CSV    = Path("gujarat_leads.csv")
PROGRESS_FILE = Path("progress.json")
TARGET_LEADS  = 600

SCROLL_DELAY   = 1.5
CLICK_DELAY    = 1.8
BETWEEN_PLACES = 0.9
SEO_TIMEOUT    = 9

# ── PROGRESS ──────────────────────────────────────────────────────────────────
# The CSV is now the authoritative lead store; progress.json only tracks which
# city|term combos are done and which business names we've already seen (dedup),
# so a resumed run doesn't re-scrape or duplicate.

def load_progress() -> tuple[set, set]:
    done: set[str] = set()
    seen: set[str] = set()
    if PROGRESS_FILE.exists():
        data = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
        done = set(data.get("done_combos", []))
        seen = set(data.get("seen_names", []))
        # Migrate the old format that stored every full lead in progress.json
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


# ── SEO CHECK — social detection ─────────────────────────────────────────────

# Patterns that are NOT real business social pages (sharing buttons, pixels, etc.)
_FB_SKIP  = re.compile(r"/(sharer|share|plugins|tr|video|photo|events|groups|pages/create|login|dialog)", re.I)
_IG_SKIP  = re.compile(r"/(p/|reel/|explore/|accounts/)", re.I)

def _extract_social_urls(html: str) -> tuple[str, str, str]:
    """
    Search raw HTML text for social URLs — works even when links are inside
    JS variables, data-attrs, template literals, or font-icon anchors.
    Returns (facebook_url, instagram_url, linkedin_url).
    """
    facebook_url = instagram_url = linkedin_url = ""

    fb_m = re.search(
        r'(?:href|src|content|url|link)[\s]*[=:]["\s]*'
        r'(https?://(?:www\.)?facebook\.com/([A-Za-z0-9._%-]{3,}))',
        html,
    )
    if fb_m and not _FB_SKIP.search(fb_m.group(1)):
        facebook_url = fb_m.group(1).rstrip("/")

    ig_m = re.search(
        r'(?:href|src|content|url|link)[\s]*[=:]["\s]*'
        r'(https?://(?:www\.)?instagram\.com/([A-Za-z0-9._]{2,}))',
        html,
    )
    if ig_m and not _IG_SKIP.search(ig_m.group(1)):
        instagram_url = ig_m.group(1).rstrip("/")

    li_m = re.search(
        r'(https?://(?:www\.)?linkedin\.com/(?:company|in)/([A-Za-z0-9._-]{2,}))',
        html,
    )
    if li_m:
        linkedin_url = li_m.group(1).rstrip("/")

    return facebook_url, instagram_url, linkedin_url


def scrape_phone_from_website(url: str) -> str:
    """
    Try to find a phone number on the business website.
    Used as fallback when Google Maps didn't return a number.
    Priority: tel: href links > visible text patterns.
    """
    try:
        r = requests.get(
            url, timeout=SEO_TIMEOUT,
            headers={"User-Agent": BROWSER_UA},
            allow_redirects=True,
        )
        if r.status_code >= 400:
            return ""

        soup = BeautifulSoup(r.text, "lxml")

        # 1. tel: href links — most reliable
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith("tel:"):
                digits = re.sub(r"\D", "", href[4:])
                if digits.startswith("91") and len(digits) == 12:
                    digits = digits[2:]
                if re.match(r"[6-9]\d{9}$", digits):
                    return digits

        # 2. Scan page text for Indian mobile numbers
        text = soup.get_text(" ")
        for pat in [
            r"\+91[\s\-]?([6-9]\d{4})[\s\-]?(\d{5})",
            r"\b([6-9]\d{4})\s(\d{5})\b",
            r"\b([6-9]\d{9})\b",
        ]:
            m = re.search(pat, text)
            if m:
                digits = re.sub(r"\D", "", m.group(0))
                if digits.startswith("91"):
                    digits = digits[2:]
                if re.match(r"[6-9]\d{9}$", digits):
                    return digits

    except Exception:
        pass
    return ""


def check_seo(url: str) -> dict:
    empty = dict(
        ssl=False, has_title=False, title="",
        has_meta_desc=False, mobile_ready=False,
        has_social=False, facebook_url="", instagram_url="",
        reachable=False,
    )
    try:
        r = requests.get(
            url, timeout=SEO_TIMEOUT,
            headers={"User-Agent": BROWSER_UA},
            allow_redirects=True,
        )
        if r.status_code >= 400:
            return empty

        soup = BeautifulSoup(r.text, "lxml")
        title_el  = soup.find("title")
        meta_desc = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
        viewport  = soup.find("meta", attrs={"name": re.compile(r"^viewport$", re.I)})

        fb_url, ig_url, _ = _extract_social_urls(r.text)

        return dict(
            ssl=r.url.startswith("https"),
            has_title=bool(title_el and (title_el.text or "").strip()),
            title=((title_el.text or "").strip()[:120] if title_el else ""),
            has_meta_desc=bool(meta_desc and meta_desc.get("content")),
            mobile_ready=bool(viewport),
            has_social=bool(fb_url or ig_url),
            facebook_url=fb_url,
            instagram_url=ig_url,
            reachable=True,
        )
    except Exception:
        return empty


def enrich_lead(lead: dict) -> dict:
    """
    Inline enrichment for ONE lead, run right before it is written to the CSV.
    Replaces the old slow terminal `run_seo_checks` bulk pass (a single point of
    failure). If the business has a website, check its SEO and, when Maps gave no
    phone, try to pull one off the site.
    """
    website = lead.get("website")
    if website:
        lead["_seo"] = check_seo(website)
        if not (lead.get("phone") or "").strip():
            found = scrape_phone_from_website(website)
            if found:
                lead["phone"] = found
    else:
        lead["_seo"] = {}
    return lead


# ── PLAYWRIGHT HELPERS ────────────────────────────────────────────────────────

async def dismiss_dialogs(page) -> None:
    for sel in [
        'button[aria-label="Accept all"]',
        'button[aria-label="Reject all"]',
        'button[jsname="higCR"]',
    ]:
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=1500):
                await btn.click()
                await asyncio.sleep(0.5)
                break
        except Exception:
            pass


async def scroll_feed(page, target: int) -> None:
    feed = page.locator('div[role="feed"]')
    try:
        await feed.wait_for(timeout=8000)
    except PWTimeout:
        return
    stall = last = 0
    while stall < 4:
        links = page.locator('div[role="feed"] a[href*="/maps/place/"]')
        count = await links.count()
        if count >= target:
            break
        try:
            if await page.locator("text=You've reached the end").is_visible(timeout=400):
                break
        except Exception:
            pass
        await feed.evaluate("el => el.scrollBy(0, 3000)")
        await asyncio.sleep(SCROLL_DELAY)
        stall = stall + 1 if count == last else 0
        last  = count


async def feed_review_count(link_el) -> int:
    """
    Read review count from the feed card WITHOUT navigating to the place page.
    Returns the count, or -1 if not readable (treat as unknown = navigate anyway).
    """
    try:
        card = link_el.locator("xpath=ancestor::div[@class][3]")
        text = (await card.text_content(timeout=1000)) or ""
        m = re.search(r'\(([\d,]+)\)', text)
        if m:
            return int(m.group(1).replace(",", ""))
    except Exception:
        pass
    return -1   # unknown


async def extract_place_data(detail_page, href: str) -> dict | None:
    try:
        full_url = href if href.startswith("http") else f"https://www.google.com{href}"
        await detail_page.goto(full_url, wait_until="domcontentloaded", timeout=15000)
        await asyncio.sleep(CLICK_DELAY)

        # Name
        name = ""
        try:
            name = (await detail_page.locator("h1").first.text_content(timeout=4000) or "").strip()
        except Exception:
            pass
        if not name:
            return None

        # Website
        website = ""
        try:
            website = (
                await detail_page.locator('a[data-item-id="authority"]')
                .first.get_attribute("href", timeout=3000) or ""
            )
        except Exception:
            pass

        # Phone
        phone = ""
        try:
            lbl = (
                await detail_page.locator('button[data-item-id^="phone:tel"]')
                .first.get_attribute("aria-label", timeout=3000) or ""
            )
            phone = re.sub(r"^Phone:\s*", "", lbl).strip()
        except Exception:
            pass

        # Address
        address = ""
        try:
            lbl = (
                await detail_page.locator('button[data-item-id="address"]')
                .first.get_attribute("aria-label", timeout=3000) or ""
            )
            address = re.sub(r"^Address:\s*", "", lbl).strip()
        except Exception:
            pass

        # Rating + reviews
        rating = reviews = ""
        try:
            lbl = (
                await detail_page.locator('[aria-label*=" stars"]')
                .first.get_attribute("aria-label", timeout=3000) or ""
            )
            m = re.search(r"([\d.]+)\s*stars?\s*([\d,]+)\s*review", lbl, re.I)
            if m:
                rating  = m.group(1)
                reviews = m.group(2).replace(",", "")
        except Exception:
            pass

        if not rating:
            try:
                lbl = (
                    await detail_page.locator('span[aria-label*=" stars"]')
                    .first.get_attribute("aria-label", timeout=2000) or ""
                )
                m = re.search(r"([\d.]+)", lbl)
                if m:
                    rating = m.group(1)
            except Exception:
                pass

        if not reviews:
            try:
                lbl = (
                    await detail_page.locator('span[aria-label*="review"]')
                    .first.get_attribute("aria-label", timeout=2000) or ""
                )
                m = re.search(r"([\d,]+)\s*review", lbl, re.I)
                if m:
                    reviews = m.group(1).replace(",", "")
            except Exception:
                pass

        # Social links directly on the Maps listing page (GMB "About" section)
        gmb_facebook = gmb_instagram = ""
        try:
            links = detail_page.locator('a[href*="facebook.com"], a[href*="instagram.com"]')
            cnt = await links.count()
            for i in range(min(cnt, 6)):
                href_s = (await links.nth(i).get_attribute("href")) or ""
                if "facebook.com" in href_s and not gmb_facebook:
                    if not _FB_SKIP.search(href_s):
                        gmb_facebook = href_s.rstrip("/")
                elif "instagram.com" in href_s and not gmb_instagram:
                    if not _IG_SKIP.search(href_s):
                        gmb_instagram = href_s.rstrip("/")
        except Exception:
            pass

        return dict(
            name=name,
            phone=phone,
            address=address,
            website=website,
            rating=rating,
            review_count=reviews,
            gmb_facebook=gmb_facebook,
            gmb_instagram=gmb_instagram,
        )

    except Exception:
        return None


# ── MAIN SCRAPER ──────────────────────────────────────────────────────────────

async def scrape_all(cities: list[str], terms: list[str], target: int,
                     writer: LeadWriter, test_mode: bool = False) -> None:
    done, seen_names = load_progress()

    print(f"Starting: {writer.written} leads in CSV, {len(done)} combos done\n")

    async with async_playwright() as pw:
        ctx = await launch_hardened_context(pw)
        main_page   = await ctx.new_page()
        detail_page = await ctx.new_page()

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
                url   = f"https://www.google.com/maps/search/{quote_plus(query)}"
                print(f"[{writer.written}/{target}] {query}")

                try:
                    await main_page.goto(url, wait_until="domcontentloaded", timeout=20000)
                    await human_delay(1.5)
                    await pause_if_captcha(main_page, "Google Maps")
                    await dismiss_dialogs(main_page)

                    try:
                        await main_page.locator('div[role="feed"]').wait_for(timeout=8000)
                    except PWTimeout:
                        print("  No results — skipping")
                        done.add(combo)
                        save_progress(done, seen_names)
                        continue

                    # New businesses appear at the BOTTOM of Maps results.
                    await scroll_feed(main_page, 80)

                    link_els   = main_page.locator('div[role="feed"] a[href*="/maps/place/"]')
                    feed_count = await link_els.count()
                    print(f"  {feed_count} results in feed (scanning all for new businesses)")

                    # Pre-read review counts from cards to skip established
                    # businesses without navigating to their full pages.
                    candidates: list[tuple[int, str]] = []
                    for i in range(feed_count):
                        link = link_els.nth(i)
                        h    = await link.get_attribute("href")
                        if not h:
                            continue
                        pre_count = await feed_review_count(link)
                        if pre_count == -1 or pre_count <= MAX_NEW_REVIEWS:
                            candidates.append((pre_count, h))

                    candidates.sort(key=lambda x: x[0] if x[0] >= 0 else 0)

                    skipped_established = feed_count - len(candidates)
                    print(f"  {len(candidates)} new-business candidates "
                          f"(skipped {skipped_established} established from feed preview)")

                    added = 0
                    for pre_count, href in candidates:
                        if writer.written >= target:
                            break
                        data = await extract_place_data(detail_page, href)
                        if not data:
                            continue
                        actual = int(data.get("review_count") or 0)
                        if test_mode and actual > MAX_NEW_REVIEWS:
                            continue
                        key = data["name"].lower().strip()
                        if key in seen_names:
                            continue
                        seen_names.add(key)
                        data["city"]       = city
                        data["query"]      = term
                        data["source"]     = "google_maps"
                        data["is_new_biz"] = actual <= MAX_NEW_REVIEWS

                        # Enrich + write to CSV IMMEDIATELY (durable on disk now).
                        enrich_lead(data)
                        wrote = writer.append(data)

                        stage = business_stage(actual)
                        tag   = "" if actual <= MAX_NEW_REVIEWS else " [established - goes to end]"
                        mark  = "+" if wrote else "-(no phone, skipped)"
                        if wrote:
                            added += 1
                        print(f"  {mark} [{stage}]{tag} {data['name']} | {data['phone'] or 'no phone'}")
                        await human_delay(BETWEEN_PLACES)

                    print(f"  added {added} (CSV total: {writer.written})")

                except Exception as exc:
                    print(f"  ERROR: {exc}")

                done.add(combo)
                save_progress(done, seen_names)
                # Longer pause between combos looks more human / fewer captchas.
                await human_delay(2.5)

        await ctx.close()


# ── ENTRY POINT ───────────────────────────────────────────────────────────────

async def main(test_mode: bool = False, limit: int | None = None,
               region: str = "all", terms_override: str | None = None) -> None:
    base_cities = REGION_GROUPS.get(region, NORTH_INDIA_CITIES)
    terms = ([t.strip() for t in terms_override.split(",") if t.strip()]
             if terms_override else list(SEARCH_TERMS))

    if test_mode:
        cities = base_cities[:2]   # first 2 cities of the chosen region
        terms  = terms[:2]
        target = 15
    else:
        cities = base_cities
        target = limit or TARGET_LEADS

    print(f"Region: {region} ({len(cities)} cities) | {len(terms)} categories | target {target}")

    with LeadWriter(OUTPUT_CSV) as writer:
        try:
            await scrape_all(cities, terms, target, writer, test_mode=test_mode)
        finally:
            print(f"\nSaved {writer.written} leads (with phone) -> {writer.path.resolve()}")
            if writer.skipped_no_phone:
                print(f"  ({writer.skipped_no_phone} scraped businesses had no phone — skipped)")
            if writer.written and writer.session_path:
                print(f"  This run's new leads -> {writer.session_path.resolve()}")

    # Remove any duplicates (e.g. businesses also present from a prior run) and
    # sort best-first. Rows are already safely on disk, so this loses nothing.
    dedupe_csv_in_place(writer.path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true",
                        help="Quick test: a few cities, 2 terms")
    parser.add_argument("--limit", type=int, default=None,
                        help="Stop after this many leads (e.g. --limit 100)")
    parser.add_argument("--region", default="all",
                        choices=["gujarat", "rajasthan", "upuk", "ncr", "all"],
                        help="Which region to scrape (default: all)")
    parser.add_argument("--terms", default=None,
                        help='Comma-separated categories to override the default set, '
                             'e.g. --terms "interior designer,architect"')
    args = parser.parse_args()
    try:
        asyncio.run(main(test_mode=args.test, limit=args.limit,
                         region=args.region, terms_override=args.terms))
    except KeyboardInterrupt:
        print("\nInterrupted — leads already scraped are saved in the CSV; "
              "progress saved to progress.json")
        sys.exit(130)
