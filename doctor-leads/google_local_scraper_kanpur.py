"""
Google local-pack (udm=1) scraper for Kanpur doctor / clinic phones.

Kanpur-specific fork of google_local_scraper.py. Query list is weighted toward
dentist + dermatologist (the priority specialties for this run — target ~500
unique-phone doctors) with a locality pass over Kanpur neighbourhoods, plus a
lighter general-specialty pass for overall coverage.

Usage:
    python google_local_scraper_kanpur.py --out google_kanpur.csv
    python google_local_scraper_kanpur.py --max-queries 30
    python google_local_scraper_kanpur.py --headless

Notes:
- Google rate-limits hard. After ~50-100 queries you may see CAPTCHA. Script
  checks for it and stops cleanly with a partial CSV.
- Polite delays (8-15s between queries).
- Re-running with a different --max-queries / query list is safe: existing
  rows are loaded and deduped by phone, so new queries only add new uniques.
"""

from __future__ import annotations

import argparse
import csv
import random
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Set
from urllib.parse import quote_plus

from bs4 import BeautifulSoup
from playwright.sync_api import Page, sync_playwright, TimeoutError as PWTimeout

# ---------- CONFIG ----------
DEFAULT_CITY = "Kanpur"
DEFAULT_OUTPUT = "google_kanpur.csv"

# Kanpur neighbourhoods — narrow geographic queries, used for the priority pass
LOCALITIES = [
    "Civil Lines", "Swaroop Nagar", "Kakadeo", "Kidwai Nagar",
    "Arya Nagar", "Govind Nagar", "Vikas Nagar", "Kalyanpur",
    "Ashok Nagar", "Barra", "Ratanlal Nagar", "Harsh Nagar",
    "Tilak Nagar", "Naubasta", "Fazalganj", "Shastri Nagar",
]

# City-wide dentist / dermatologist variants — priority specialties
PRIORITY_SPECIALTIES = [
    "dentist", "dental clinic", "best dentist", "root canal specialist",
    "orthodontist", "dental implant clinic",
    "dermatologist", "skin specialist", "skin clinic",
    "cosmetic dermatologist", "dermatology clinic", "hair transplant clinic",
]

# Secondary pass — broader doctor coverage, lower priority (fills out the 500)
GENERAL_SPECIALTIES = [
    "doctors", "clinics", "best clinic",
    "gynecologist", "obstetrician",
    "pediatrician", "child specialist",
    "cardiologist", "orthopedic doctor",
    "ent specialist", "neurologist",
    "psychiatrist", "urologist",
    "gastroenterologist", "ophthalmologist",
    "physiotherapist", "homeopathy doctor",
    "ayurveda doctor", "general physician",
    "diabetologist", "diagnostic centre",
]

# Round 2 top-up — additional Kanpur localities (priority dentist/derm) plus
# niche specialties not yet covered, appended so --skip-queries can resume
# cleanly past the first 65 queries.
EXTRA_LOCALITIES = [
    "Panki", "Chakeri", "Colonelganj", "Juhi", "Rawatpur", "Yashoda Nagar",
]
EXTRA_SPECIALTIES = [
    "oncologist", "nephrologist", "plastic surgeon", "ivf clinic",
    "pathology lab", "neurosurgeon", "cosmetic surgeon", "sexologist",
    "endocrinologist", "fertility clinic",
]

# How long to wait per page
INITIAL_LOAD_WAIT = 4.0
SCROLL_WAIT = 2.0
QUERY_DELAY_MIN = 8.0
QUERY_DELAY_MAX = 15.0
MAX_SCROLL_ROUNDS = 6

# Phone-shaped regex (Indian formats — covers +91, 10-digit mobile, STD landline)
PHONE_RE = re.compile(
    r"(?:\+?91[\s\-]?)?(?:[6-9]\d{4}[\s\-]?\d{5})|0\d{2,4}[\s\-]?\d{6,8}"
)

# Match only the actual Google block page, not random JS/ad mentions of "captcha"
CAPTCHA_URL_MARKERS = ["/sorry/index", "/sorry/CaptchaRedirect"]
CAPTCHA_TITLE_MARKERS = ["before you continue", "unusual traffic from your computer"]
# ----------------------------


def clean_phone(p: str) -> str:
    """Last 10 digits, used as dedupe key."""
    digits = re.sub(r"[^0-9]", "", p)
    return digits[-10:] if len(digits) >= 10 else digits


def is_blocked(page_url: str, html: str) -> bool:
    if any(m in page_url for m in CAPTCHA_URL_MARKERS):
        return True
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    title = (m.group(1) if m else "").lower()
    return any(t in title for t in CAPTCHA_TITLE_MARKERS)


def build_queries(city: str, max_queries: Optional[int], skip_queries: int = 0) -> List[str]:
    qs: List[str] = []
    # Priority pass: dentist + dermatologist in every locality (highest yield
    # per query for the two specialties we most need volume on).
    for loc in LOCALITIES:
        qs.append(f"dentist {loc} {city}")
        qs.append(f"dermatologist {loc} {city}")
    # City-wide dentist/dermatologist variants (catches clinics that don't
    # tag a specific locality in their listing).
    for sp in PRIORITY_SPECIALTIES:
        qs.append(f"{sp} {city}")
    # Secondary pass: general specialties for overall doctor coverage.
    for sp in GENERAL_SPECIALTIES:
        qs.append(f"{sp} {city}")
    # Round 2 top-up: more dentist/derm localities + niche specialties.
    for loc in EXTRA_LOCALITIES:
        qs.append(f"dentist {loc} {city}")
        qs.append(f"dermatologist {loc} {city}")
    for sp in EXTRA_SPECIALTIES:
        qs.append(f"{sp} {city}")
    if skip_queries:
        qs = qs[skip_queries:]
    if max_queries:
        qs = qs[:max_queries]
    return qs


def google_local_url(query: str) -> str:
    return f"https://www.google.com/search?q={quote_plus(query)}&udm=1&hl=en&gl=in"


def scroll_results_panel(page: Page) -> None:
    """Scroll the local pack results so more cards lazy-load."""
    selectors = [
        "div[role='feed']",
        "div.m6QErb",
        "div[aria-label*='Results']",
        "div.kp-blk",
    ]
    for sel in selectors:
        try:
            panel = page.query_selector(sel)
            if not panel:
                continue
            for _ in range(MAX_SCROLL_ROUNDS):
                page.evaluate(
                    "(el) => el.scrollBy(0, 1500)", panel
                )
                time.sleep(SCROLL_WAIT)
            return
        except Exception:
            continue
    for _ in range(MAX_SCROLL_ROUNDS):
        page.evaluate("window.scrollBy(0, 1500)")
        time.sleep(SCROLL_WAIT)


def extract_cards(html: str, query: str) -> List[Dict[str, str]]:
    """Pull name/phone/address/etc. from local-pack cards in the rendered HTML."""
    soup = BeautifulSoup(html, "lxml")

    cards = soup.select("div.rllt__details")
    if not cards:
        cards = soup.select("div.VkpGBb div.dbg0pd")

    results: List[Dict[str, str]] = []
    for card in cards:
        text = card.get_text(" | ", strip=True)
        parts = [p.strip() for p in text.split("|") if p.strip()]
        if not parts:
            continue

        name = parts[0]
        if name.lower() == "sponsored" or "ad centre" in text.lower():
            continue
        rating = ""
        reviews = ""
        category = ""
        address = ""
        phone = ""
        hours_status = ""
        snippet = ""

        for part in parts[1:]:
            p_low = part.lower()
            if not rating:
                m = re.match(r"^(\d\.\d)$", part)
                if m:
                    rating = m.group(1)
                    continue
            if not reviews:
                m = re.match(r"^\((\d[\d,]*)\)$", part)
                if m:
                    reviews = m.group(1).replace(",", "")
                    continue
            if not category and ("·" in part or any(
                kw in p_low for kw in (
                    "doctor", "clinic", "specialist", "hospital", "centre",
                    "center", "physician", "dentist", "surgeon",
                )
            )):
                category = part.lstrip("· ").strip()
                continue
            ph_m = PHONE_RE.search(part)
            if ph_m and not phone:
                phone = ph_m.group(0).strip()
                before = part[:ph_m.start()].rstrip(" ·").strip()
                if before and not address:
                    address = before.lstrip("· ").strip()
                continue
            if not hours_status and ("open" in p_low or "closed" in p_low or "closes" in p_low or "opens" in p_low):
                hours_status = part.lstrip("· ").strip()
                continue
            if not address and len(part) > 8 and not part.startswith("·"):
                if any(c.isdigit() for c in part) or "," in part:
                    address = part
                    continue
            if not snippet and part.startswith('"'):
                snippet = part.strip('"')

        if not phone:
            continue

        address = re.sub(r"\s*·\s*\d+\s*$", "", address).strip()

        results.append({
            "name": name,
            "category": category,
            "address": address,
            "phone": phone,
            "phone_clean": clean_phone(phone),
            "rating": rating,
            "reviews": reviews,
            "hours_status": hours_status,
            "snippet": snippet,
            "query": query,
            "source": "google_local",
        })

    return results


def load_existing(out_path: Path) -> List[Dict[str, str]]:
    if not out_path.exists():
        return []
    with out_path.open("r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_rows(out_path: Path, rows: List[Dict[str, str]]) -> None:
    fieldnames = [
        "name", "category", "address", "phone", "phone_clean",
        "rating", "reviews", "hours_status", "snippet", "query", "source",
    ]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fieldnames})


def run(city: str, output: str, max_queries: Optional[int], headless: bool, skip_queries: int = 0) -> None:
    out_path = Path(output)
    existing = load_existing(out_path)
    seen_phones: Set[str] = {r.get("phone_clean", "") for r in existing if r.get("phone_clean")}
    all_rows: List[Dict[str, str]] = list(existing)
    print(f"existing rows: {len(existing)} (phones in dedupe set: {len(seen_phones)})")

    queries = build_queries(city, max_queries, skip_queries)
    print(f"will run {len(queries)} queries against Google local pack")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
            ],
        )
        ctx = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 900},
            locale="en-IN",
        )
        ctx.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        page = ctx.new_page()

        try:
            for i, q in enumerate(queries, start=1):
                url = google_local_url(q)
                print(f"\n[{i}/{len(queries)}] {q}")
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                except PWTimeout:
                    print("  goto timeout — skipping")
                    continue
                time.sleep(INITIAL_LOAD_WAIT)

                html = page.content()
                if is_blocked(page.url, html):
                    print("  [BLOCKED] Google CAPTCHA / unusual-traffic page. "
                          "Stopping and saving partial results.")
                    break

                scroll_results_panel(page)
                html = page.content()
                cards = extract_cards(html, q)

                new_rows = 0
                for r in cards:
                    pc = r["phone_clean"]
                    if not pc or pc in seen_phones:
                        continue
                    seen_phones.add(pc)
                    all_rows.append(r)
                    new_rows += 1
                print(f"  cards={len(cards)}  new_unique_phones={new_rows}  total={len(all_rows)}")

                if i % 5 == 0:
                    write_rows(out_path, all_rows)

                time.sleep(random.uniform(QUERY_DELAY_MIN, QUERY_DELAY_MAX))
        finally:
            write_rows(out_path, all_rows)
            browser.close()

    print(f"\nDONE. {len(all_rows)} unique-phone rows -> {out_path}")


def main() -> None:
    p = argparse.ArgumentParser(
        description="Scrape Google local pack (udm=1) for Kanpur doctor / clinic phones"
    )
    p.add_argument("--city", default=DEFAULT_CITY)
    p.add_argument("--out", default=DEFAULT_OUTPUT)
    p.add_argument("--max-queries", type=int, default=None,
                   help="cap the number of search queries (default: all)")
    p.add_argument("--headless", action="store_true",
                   help="run Chromium headless (more detectable but invisible)")
    p.add_argument("--skip-queries", type=int, default=0,
                   help="skip the first N queries in the built list (resume point)")
    args = p.parse_args()
    run(args.city, args.out, args.max_queries, args.headless, args.skip_queries)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\ninterrupted")
        sys.exit(130)
