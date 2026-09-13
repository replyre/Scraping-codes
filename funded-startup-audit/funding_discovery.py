"""
STAGE 1 — find funding announcements from the last 12 months.  Cost: zero.

Two free sources, merged and deduped:

  1. Google News RSS  (no key, no quota worth worrying about). A query matrix of
     round-stage terms x raise-verbs, restricted to the last year with Google's
     `when:365d` operator. Run twice: once with India locale/keyword, once
     globally (`geo_hint` records which pass produced the row).

  2. Publisher listing pages / sitemaps — Entrackr, Inc42, VCCircle, YourStory.
     Their headlines are extremely regular ("X raises $Ymn in Series A led by Z"),
     which makes Stage 2's parsing far more reliable than generic news.

Output: funding_raw.csv — one row per announcement URL, written and flushed the
moment it is found.

Run:  py -3 funding_discovery.py            (full sweep)
      py -3 funding_discovery.py --limit 40  (stop after 40 new rows)
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bs4 import BeautifulSoup

from http_utils import fetch, polite_sleep, q
from store import HERE, CsvStore, log

OUT = HERE / "funding_raw.csv"

FIELDNAMES = ["title", "url", "publisher", "published_date", "geo_hint", "snippet", "found_via"]

# ── QUERY MATRIX ────────────────────────────────────────────────────────────
# Rahul wants ANY stage, so every common round label is swept separately —
# a single generic "funding" query returns mostly the same big headlines.
ROUND_TERMS = [
    "pre-seed round", "seed round", "pre-Series A", "Series A", "Series B",
    "Series C", "Series D", "Series E", "bridge round", "angel round",
    "growth round", "extension round", "pre-IPO round",
]
RAISE_VERBS = ["raises", "secures", "bags", "closes"]

# Publishers that mean "this is an Indian startup" without needing body text.
INDIAN_PUBLISHERS = {
    "entrackr", "inc42", "vccircle", "yourstory", "economic times", "et tech",
    "moneycontrol", "livemint", "mint", "business standard", "financial express",
    "the hindu businessline", "cnbctv18", "startupstorymedia", "techcircle",
}

# ── SOURCE 1: GOOGLE NEWS RSS ───────────────────────────────────────────────


def _gnews_url(query: str, india: bool) -> str:
    loc = "hl=en-IN&gl=IN&ceid=IN:en" if india else "hl=en-US&gl=US&ceid=US:en"
    return f"https://news.google.com/rss/search?q={q(query + ' when:365d')}&{loc}"


def _parse_rss(xml: str, geo_hint: str) -> list[dict]:
    if not xml.strip():
        return []
    soup = BeautifulSoup(xml, "xml")
    out = []
    for item in soup.find_all("item"):
        title = (item.title.text if item.title else "").strip()
        link = (item.link.text if item.link else "").strip()
        if not title or not link:
            continue
        src = item.find("source")
        publisher = (src.text.strip() if src else "")
        # Google appends " - Publisher" to the headline; strip it for clean parsing.
        if publisher and title.endswith(f" - {publisher}"):
            title = title[: -(len(publisher) + 3)].strip()
        pub = item.find("pubDate")
        out.append({
            "title": title,
            "url": link,
            "publisher": publisher,
            "published_date": _norm_date(pub.text if pub else ""),
            "geo_hint": geo_hint,
            "snippet": _text_of(item.find("description")),
            "found_via": "google_news_rss",
        })
    return out


def _text_of(el) -> str:
    if el is None:
        return ""
    return re.sub(r"\s+", " ", BeautifulSoup(el.text, "lxml").get_text(" ")).strip()[:300]


def _norm_date(s: str) -> str:
    """RFC-822 / ISO / messy -> 'YYYY-MM-DD'. Unparseable -> ''."""
    s = (s or "").strip()
    if not s:
        return ""
    for fmt in ("%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S %z",
                "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    return m.group(0) if m else ""


def sweep_google_news(store: CsvStore, limit: int | None) -> int:
    added = 0
    passes = [("IN", True), ("GLOBAL", False)]
    for geo_hint, india in passes:
        for term in ROUND_TERMS:
            for verb in RAISE_VERBS:
                query = f'startup {verb} "{term}"'
                if india:
                    query += " India"
                xml = fetch(_gnews_url(query, india))
                items = _parse_rss(xml, geo_hint)
                new = 0
                for it in items:
                    if store.done(it["url"]):
                        continue
                    store.append(it)
                    new += 1
                    added += 1
                    if limit and store.written >= limit:
                        log(f"  limit reached ({limit} new rows)")
                        return added
                log(f"  [{geo_hint}] {verb} \"{term}\": {len(items)} items, {new} new")
                polite_sleep(1.0)
    return added


# ── SOURCE 2: PUBLISHER LISTINGS ────────────────────────────────────────────
# Listing pages rather than sitemaps: the anchor text IS the headline, so no
# second fetch per article is needed.

PUBLISHER_LISTINGS = [
    # Verified reachable. Entrackr has no working /category/funding/ path — it is
    # covered by its sitemap instead (see sweep_entrackr_sitemap below).
    ("Inc42", "https://inc42.com/tag/funding/page/{}/", 8),
    ("Inc42Buzz", "https://inc42.com/buzz/page/{}/", 5),
    ("VCCircle", "https://www.vccircle.com/sector/startups/page/{}", 4),
    ("YourStory", "https://yourstory.com/category/funding/page/{}", 3),
]

FUNDING_HEADLINE = re.compile(
    r"\b(raises?|raised|bags?|secures?|nets?|mops up|closes?|picks up|lands?|"
    r"funding|funded|round|investment)\b", re.I)


def sweep_publishers(store: CsvStore, limit: int | None) -> int:
    added = 0
    for name, tmpl, pages in PUBLISHER_LISTINGS:
        for page in range(1, pages + 1):
            url = tmpl.format(page)
            html = fetch(url)
            if not html:
                log(f"  [{name}] page {page}: unreachable, skipping")
                polite_sleep(1.5)
                continue
            soup = BeautifulSoup(html, "lxml")
            seen_here = 0
            new = 0
            for a in soup.find_all("a", href=True):
                title = re.sub(r"\s+", " ", a.get_text(" ")).strip()
                href = a["href"]
                if len(title) < 25 or not FUNDING_HEADLINE.search(title):
                    continue
                if href.startswith("/"):
                    root = re.match(r"^(https?://[^/]+)", url)
                    href = (root.group(1) if root else "") + href
                if not href.startswith("http"):
                    continue
                seen_here += 1
                if store.done(href):
                    continue
                store.append({
                    "title": title,
                    "url": href,
                    "publisher": name,
                    "published_date": _date_from_url(href),
                    "geo_hint": "IN",
                    "snippet": "",
                    "found_via": f"{name.lower()}_listing",
                })
                new += 1
                added += 1
                if limit and store.written >= limit:
                    log(f"  limit reached ({limit} new rows)")
                    return added
            log(f"  [{name}] page {page}: {seen_here} funding headlines, {new} new")
            polite_sleep(1.6)
    return added


# ── SOURCE 3 (opt-in depth pass): ENTRACKR PER-DAY SITEMAPS ─────────────────
# Entrackr has no working funding category page, but it publishes one sitemap per
# day (`sitemap_YYYY-MM-DD.xml`). Sweeping the last 365 of them gives the most
# complete Indian funding coverage available for free. Slugs alone are ambiguous
# (Entrackr writes both "<sector> startup <name> raises ..." and "<investor> leads
# ... in startup <name>"), so the real <title> is fetched for slugs that look like
# funding — accurate, but one extra request per article. Off by default; run with
# `--source entrackr` when you want depth beyond Google News.

FUNDING_SLUG = re.compile(
    r"(raises?|raised|bags?|secures?|nets?|mops-up|closes?|picks-up|lands?|"
    r"funding|seed-round|series-[a-e]|pre-seed|led-by|leads-)", re.I)

SLUG_SKIP = re.compile(
    r"(fund-i|fund-ii|fund-iii|fund-iv|maiden-fund|acquisition|acquires|"
    r"revenue|profit|loss|appoints|resigns|ipo|q[1-4]-fy)", re.I)


def sweep_entrackr_sitemap(store: CsvStore, limit: int | None, days: int = 365) -> int:
    index = fetch("https://entrackr.com/sitemap.xml")
    if not index:
        log("  [Entrackr] sitemap index unreachable, skipping")
        return 0
    soup = BeautifulSoup(index, "xml")
    day_maps = [l.text for l in soup.find_all("loc") if re.search(r"sitemap_20\d\d-\d\d-\d\d", l.text)]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    day_maps = [u for u in day_maps if (re.search(r"(20\d\d-\d\d-\d\d)", u).group(1) >= cutoff)]
    log(f"  [Entrackr] {len(day_maps)} day-sitemaps inside the {days}-day window")

    added = 0
    for i, dm in enumerate(day_maps, 1):
        day = re.search(r"(20\d\d-\d\d-\d\d)", dm).group(1)
        xml = fetch(dm)
        if not xml:
            continue
        urls = [l.text for l in BeautifulSoup(xml, "xml").find_all("loc")]
        cands = [u for u in urls if FUNDING_SLUG.search(u) and not SLUG_SKIP.search(u)]
        new = 0
        for u in cands:
            if store.done(u):
                continue
            title = _page_title(u) or _title_from_slug(u)
            if not title:
                continue
            store.append({
                "title": title, "url": u, "publisher": "Entrackr",
                "published_date": day, "geo_hint": "IN", "snippet": "",
                "found_via": "entrackr_sitemap",
            })
            new += 1
            added += 1
            if limit and store.written >= limit:
                log(f"  limit reached ({limit} new rows)")
                return added
            polite_sleep(0.8)
        if i % 10 == 0 or new:
            log(f"  [Entrackr] {day}: {len(cands)} funding-ish, {new} new  ({i}/{len(day_maps)})")
        polite_sleep(0.6)
    return added


def _page_title(url: str) -> str:
    html = fetch(url, timeout=18, retries=1)
    if not html:
        return ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if not m:
        return ""
    title = re.sub(r"\s+", " ", BeautifulSoup(m.group(1), "lxml").get_text()).strip()
    # Strip the trailing " - Entrackr" / " | Entrackr" site suffix.
    return re.sub(r"\s*[-|]\s*Entrackr.*$", "", title, flags=re.I).strip()


def _title_from_slug(url: str) -> str:
    slug = url.rstrip("/").split("/")[-1]
    slug = re.sub(r"-\d{6,}$", "", slug)          # drop Entrackr's numeric id
    return slug.replace("-", " ").strip()


def _date_from_url(url: str) -> str:
    """Most of these publishers put /YYYY/MM/ in the article path."""
    m = re.search(r"/(20\d{2})/(\d{2})(?:/(\d{2}))?/", url)
    if not m:
        return ""
    y, mo, d = m.group(1), m.group(2), m.group(3) or "01"
    return f"{y}-{mo}-{d}"


# ── MAIN ────────────────────────────────────────────────────────────────────


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None,
                    help="stop after this many NEW rows (smoke tests)")
    ap.add_argument("--source", choices=["all", "news", "publishers", "entrackr"],
                    default="all", help="'entrackr' is the slow opt-in depth pass")
    ap.add_argument("--days", type=int, default=365,
                    help="window for the entrackr sitemap sweep")
    args = ap.parse_args()

    cutoff = (datetime.now(timezone.utc) - timedelta(days=400)).strftime("%Y-%m-%d")
    log(f"STAGE 1 — funding discovery (last 12 months, cutoff {cutoff})")
    log(f"  output: {OUT.name}  (every row flushed to disk as it is found)")

    store = CsvStore(OUT, FIELDNAMES, key_field="url")
    already = len(store._keys)
    log(f"  {already} announcement(s) already on disk — those are skipped\n")

    try:
        if args.source in ("all", "publishers"):
            log("Source: publisher listings (Entrackr / Inc42 / VCCircle / YourStory)")
            sweep_publishers(store, args.limit)
        if args.source in ("all", "news") and not (args.limit and store.written >= args.limit):
            log("\nSource: Google News RSS")
            sweep_google_news(store, args.limit)
        if args.source == "entrackr":
            log("\nSource: Entrackr per-day sitemaps (depth pass)")
            sweep_entrackr_sitemap(store, args.limit, args.days)
    except KeyboardInterrupt:
        log("\n  interrupted — everything found so far is already saved")
    finally:
        store.close()

    log(f"\nDone. {store.written} new announcement(s) added -> {OUT.name}")


if __name__ == "__main__":
    main()
