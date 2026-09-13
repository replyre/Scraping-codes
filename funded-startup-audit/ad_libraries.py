"""
STAGE 5 — confirm ads are actually LIVE, not just that a pixel is installed.

A pixel proves setup; it does not prove spend. A company can leave the Meta pixel
on the site for a year after pausing all campaigns. These three libraries are
public, free, and show currently-running ads:

  Meta Ad Library                 facebook.com/ads/library
  Google Ads Transparency Center  adstransparency.google.com
  LinkedIn Ad Library             linkedin.com/ad-library

This is the slowest and most block-prone stage, which is exactly why it is
separate: Stage 4's output is already a usable report without it. Everything runs
through the hardened context from browser_utils.py, so a captcha pauses the run
and asks you to solve it in the visible window instead of losing progress.

Counts are deliberately reported as buckets ("1-5", "6-20", "20+") — these pages
lazy-load and paginate, so an exact total is not honestly obtainable without
scrolling forever. The bucket plus the evidence URL is what a sales call needs.

Output: ads_live.csv     Run: py -3 ad_libraries.py [--limit N] [--only NAME]
"""

from __future__ import annotations

import argparse
import asyncio
import re
import urllib.parse
from datetime import datetime, timezone

from browser_utils import human_delay, launch_hardened_context, pause_if_captcha
from store import HERE, CsvStore, load_rows, log

IN_CSV = HERE / "stack_audit.csv"
OUT = HERE / "ads_live.csv"

FIELDNAMES = [
    "company", "domain", "ads_live_meta", "meta_ad_count", "meta_instagram",
    "ads_live_google", "google_ad_count", "google_formats",
    "ads_live_linkedin", "linkedin_ad_count",
    "live_platforms", "ad_evidence_urls", "ads_checked_at", "ads_status",
]


def bucket(n: int) -> str:
    if n <= 0:
        return "0"
    if n <= 5:
        return "1-5"
    if n <= 20:
        return "6-20"
    return "20+"


def q(s: str) -> str:
    return urllib.parse.quote_plus(s)


# ── META ────────────────────────────────────────────────────────────────────

async def check_meta(page, company: str, country: str) -> dict:
    url = ("https://www.facebook.com/ads/library/?active_status=active&ad_type=all"
           f"&country={country}&q={q(company)}&search_type=keyword_unordered&media_type=all")
    res = {"ads_live_meta": "unknown", "meta_ad_count": "", "meta_instagram": "",
           "meta_url": url}
    try:
        await page.goto(url, timeout=60000, wait_until="domcontentloaded")
        await pause_if_captcha(page, "Meta Ad Library")
        await human_delay(5.0, 1.0)
        # Scroll once to trigger the lazy-loaded result grid.
        await page.mouse.wheel(0, 2500)
        await human_delay(3.0, 0.8)
        text = await page.inner_text("body")
    except Exception as exc:
        res["ads_live_meta"] = f"error ({type(exc).__name__})"
        return res

    low = text.lower()

    # The Ad Library renders in the browser profile's locale. With locale=en-IN
    # (what browser_utils uses) Facebook serves the UI in HINDI, so English-only
    # matching reported "No ads" for brands that were plainly advertising —
    # Mamaearth and boAt both false-negatived this way. Match both languages.
    if re.search(r"(no ads match|0 results|we couldn'?t find|"
                 r"कोई विज्ञापन नहीं|कोई परिणाम नहीं|कोई नतीजा नहीं)", low):
        res.update({"ads_live_meta": "No", "meta_ad_count": "0"})
        return res

    # Stated result count: "~12 results" / "~12 परिणाम".
    m = re.search(r"~?\s*([\d,]+)\s*(?:results?|परिणाम|नतीजे)", low)
    if m:
        n = int(m.group(1).replace(",", ""))
    else:
        # Otherwise count the per-ad "Library ID" label actually rendered.
        n = len(re.findall(r"library id|लाइब्रेरी id", low))
        if not n:
            n = len(re.findall(r"\bsponsored\b|प्रायोजित", low))

    res.update({"ads_live_meta": "Yes" if n else "No", "meta_ad_count": bucket(n)})
    res["meta_instagram"] = "Yes" if re.search(r"instagram|इंस्टाग्राम", low) else "No"
    return res


# ── GOOGLE ──────────────────────────────────────────────────────────────────

async def check_google(page, domain: str, region: str) -> dict:
    url = f"https://adstransparency.google.com/?region={region}&domain={q(domain)}"
    res = {"ads_live_google": "unknown", "google_ad_count": "",
           "google_formats": "", "google_url": url}
    if not domain:
        res["ads_live_google"] = "no domain"
        return res
    try:
        await page.goto(url, timeout=60000, wait_until="domcontentloaded")
        await pause_if_captcha(page, "Google Ads Transparency")
        await human_delay(6.0, 1.0)
        await page.mouse.wheel(0, 2000)
        await human_delay(3.0, 0.8)
        text = await page.inner_text("body")
    except Exception as exc:
        res["ads_live_google"] = f"error ({type(exc).__name__})"
        return res

    low = text.lower()
    if re.search(r"(no results|couldn'?t find|no ads|no matching advertisers)", low):
        res.update({"ads_live_google": "No", "google_ad_count": "0"})
        return res

    # Each ad card is rendered as a creative tile; count the format labels.
    formats = sorted({f for f in ("text", "image", "video")
                      if re.search(rf"\b{f}\b", low)})
    n = len(await page.query_selector_all(
        "creative-preview, .creative-preview, [class*='creative']")) or \
        len(re.findall(r"\bshow ad\b|\bview ad\b", low))
    res.update({
        "ads_live_google": "Yes" if n else ("Yes" if formats else "No"),
        "google_ad_count": bucket(n),
        "google_formats": ", ".join(formats),
    })
    return res


# ── LINKEDIN ────────────────────────────────────────────────────────────────

async def check_linkedin(page, company: str) -> dict:
    url = f"https://www.linkedin.com/ad-library/search?keywords={q(company)}"
    res = {"ads_live_linkedin": "unknown", "linkedin_ad_count": "", "linkedin_url": url}
    try:
        await page.goto(url, timeout=60000, wait_until="domcontentloaded")
        await pause_if_captcha(page, "LinkedIn Ad Library")
        await human_delay(5.0, 1.0)
        text = await page.inner_text("body")
    except Exception as exc:
        res["ads_live_linkedin"] = f"error ({type(exc).__name__})"
        return res

    low = text.lower()

    # LinkedIn blocks anonymous keyword search: the page renders its filter bar and
    # then "Failed to load / Please try again" with no results, for every query —
    # verified against Mamaearth and Zoho, both of which definitely advertise.
    # Reporting that as "No" would be a lie, so it is reported as blocked, and the
    # LinkedIn Insight Tag from Stage 4's pixel detection is the usable proxy.
    if re.search(r"(failed to load|please try again|sign in to continue)", low):
        res["ads_live_linkedin"] = "blocked (anon search unavailable)"
        return res

    if re.search(r"(no ads (?:to show|found)|no results|couldn'?t find|"
                 r"कोई विज्ञापन|कोई परिणाम)", low):
        res.update({"ads_live_linkedin": "No", "linkedin_ad_count": "0"})
        return res
    if "sign in" in low and "ad library" not in low:
        res["ads_live_linkedin"] = "login wall"
        return res

    n = len(re.findall(r"(?:sponsored|promoted|view ad details|प्रायोजित)", low))
    res.update({"ads_live_linkedin": "Yes" if n else "No", "linkedin_ad_count": bucket(n)})
    return res


# ── MAIN ────────────────────────────────────────────────────────────────────

async def check_one(page, row: dict) -> dict:
    company = row["company"]
    domain = row.get("domain", "")
    country = "IN" if (row.get("geo") or "IN") == "IN" else "ALL"
    region = "IN" if (row.get("geo") or "IN") == "IN" else "anywhere"

    meta = await check_meta(page, company, country)
    await human_delay(2.5)
    google = await check_google(page, domain, region)
    await human_delay(2.5)
    linkedin = await check_linkedin(page, company)

    live = []
    if meta["ads_live_meta"] == "Yes":
        live.append("Meta/Instagram" if meta.get("meta_instagram") == "Yes" else "Meta")
    if google["ads_live_google"] == "Yes":
        live.append("Google")
    if linkedin["ads_live_linkedin"] == "Yes":
        live.append("LinkedIn")

    statuses = [meta["ads_live_meta"], google["ads_live_google"], linkedin["ads_live_linkedin"]]
    status = "ok" if all(s in ("Yes", "No") for s in statuses) else "; ".join(
        s for s in statuses if s not in ("Yes", "No"))

    return {
        "company": company, "domain": domain,
        "ads_live_meta": meta["ads_live_meta"], "meta_ad_count": meta["meta_ad_count"],
        "meta_instagram": meta["meta_instagram"],
        "ads_live_google": google["ads_live_google"],
        "google_ad_count": google["google_ad_count"],
        "google_formats": google["google_formats"],
        "ads_live_linkedin": linkedin["ads_live_linkedin"],
        "linkedin_ad_count": linkedin["linkedin_ad_count"],
        "live_platforms": ", ".join(live),
        "ad_evidence_urls": " | ".join([meta["meta_url"], google["google_url"],
                                        linkedin["linkedin_url"]]),
        "ads_checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "ads_status": status,
    }


async def run(args) -> None:
    from playwright.async_api import async_playwright

    rows = load_rows(IN_CSV)
    if not rows:
        log(f"No input — run audit_stack.py first ({IN_CSV.name} is empty).")
        return
    if args.only:
        rows = [r for r in rows
                if args.only.lower() in (r.get("company", "") + r.get("domain", "")).lower()]
    rows = [r for r in rows if r.get("domain")]

    log(f"STAGE 5 — live-ad check for {len(rows)} company(ies)")
    log("  Meta Ad Library + Google Ads Transparency + LinkedIn Ad Library")
    log("  slow by nature (~40-70s each); a captcha will pause and ask you\n")

    store = CsvStore(OUT, FIELDNAMES, key_field="company")
    log(f"  {len(store._keys)} already checked — skipped\n")

    pw = await async_playwright().start()
    ctx = await launch_hardened_context(pw)
    page = await ctx.new_page()
    try:
        for i, row in enumerate(rows, 1):
            if store.done(row["company"]):
                continue
            res = await check_one(page, row)
            store.append(res)          # flushed before the next company starts
            log(f"  [{i}/{len(rows)}] {row['company'][:24]:24} "
                f"meta={res['ads_live_meta']:8} google={res['ads_live_google']:8} "
                f"li={res['ads_live_linkedin']:10} live=[{res['live_platforms']}]")
            if args.limit and store.written >= args.limit:
                log(f"  limit reached ({args.limit})")
                break
            await human_delay(3.0)
    except KeyboardInterrupt:
        log("\n  interrupted — checked rows are already saved")
    finally:
        store.close()
        try:
            await ctx.close()
        except Exception:
            pass
        try:
            await pw.stop()
        except Exception:
            pass

    log(f"\nDone -> {OUT.name} ({store.written} new row(s))")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--only", default=None)
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()
