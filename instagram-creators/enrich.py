"""
STAGE 2 — Enrich discovered creators with EXACT data from Instagram itself.

Stage 1 gives approximate data ("104K Followers") and only whatever slice of the
bio the search engine chose to show. This stage upgrades each row using
Instagram's own web endpoint:

    /api/v1/users/web_profile_info/?username=<handle>

which returns the exact follower count, the FULL bio, and — critically — the
`business_email` field that creators set on professional accounts. That field is
the real prize: it is a deliberate "contact me" address, not a regex guess.

TWO MODES, AUTO-DETECTED
------------------------
  * Logged in  (a `sessionid` cookie in browser_profile/) → the JSON endpoint.
    Exact numbers, full bio, business_email. This is the mode you want.
  * Not logged in → falls back to the public page's `og:description` meta tag,
    which gives followers + name but usually no bio. Rows it cannot read are
    marked `data_quality=blocked` and keep their Stage 1 values. Nothing is
    ever invented to fill a gap.

To switch on the good mode: run `py -3 login.py`, log into Instagram in the
window that opens, then close it. The session persists in browser_profile/.

RATE DISCIPLINE
---------------
This hits Instagram with your own account, so it is deliberately slow (4-9s
between profiles) and aborts the run after a few consecutive auth/rate errors
rather than hammering through them. Every enriched row is flushed immediately,
so stopping early is free.

Usage:
    py -3 enrich.py --sample 5      # enrich 5 rows, print a table
    py -3 enrich.py                 # enrich everything worth enriching
    py -3 enrich.py --all           # including rows already ruled out
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.async_api import async_playwright

from browser_utils import human_delay, launch_hardened_context
from creator_writer import (
    MAX_FOLLOWERS,
    MIN_FOLLOWERS,
    CreatorWriter,
    build_row,
    extract_email,
    followers_from_text,
    sort_csv_in_place,
)

INPUT_CSV = Path("rakhi_creators.csv")
OUTPUT_CSV = Path("rakhi_creators_enriched.csv")

# Instagram's public web client id. Required or the endpoint 404s.
IG_APP_ID = "936619743392459"
PROFILE_API = "https://www.instagram.com/api/v1/users/web_profile_info/?username="

# Abort after this many consecutive failures — that means rate-limited, and
# pushing on would only risk the account.
MAX_CONSECUTIVE_FAILURES = 5


# ── SESSION DETECTION ─────────────────────────────────────────────────────────

async def is_logged_in(context) -> bool:
    cookies = await context.cookies("https://www.instagram.com")
    return any(c["name"] == "sessionid" and c.get("value") for c in cookies)


# ── FETCHERS ──────────────────────────────────────────────────────────────────

async def fetch_via_api(context, handle: str) -> dict | None:
    """
    Exact profile data via the web endpoint. Returns a normalised dict, or None
    when the profile is gone / private-blocked / we got rate-limited.
    """
    try:
        resp = await context.request.get(
            PROFILE_API + handle,
            headers={
                "x-ig-app-id": IG_APP_ID,
                "x-requested-with": "XMLHttpRequest",
                "referer": f"https://www.instagram.com/{handle}/",
                "accept": "*/*",
            },
            timeout=30_000,
        )
    except Exception:
        return None

    if resp.status != 200:
        return None
    try:
        user = (await resp.json())["data"]["user"]
    except Exception:
        return None
    if not user:
        return None

    followers = int(user.get("edge_followed_by", {}).get("count") or -1)
    posts = user.get("edge_owner_to_timeline_media", {}).get("count")
    bio = user.get("biography") or ""

    # Instagram exposes up to three contact fields; prefer the explicit ones.
    business_email = (user.get("business_email") or "").strip()
    public_email = (user.get("public_email") or "").strip()
    email = business_email or public_email or extract_email(bio)
    contact_source = ("business_email" if business_email
                      else "public_email" if public_email
                      else "bio_regex" if email else "none")

    phone = (user.get("business_phone_number")
             or user.get("public_phone_number") or "")

    return {
        "display_name": user.get("full_name") or "",
        "bio": bio,
        "followers": followers,
        "followers_display": f"{followers:,}" if followers >= 0 else "unknown",
        "posts": str(posts) if posts is not None else "unknown",
        "category": user.get("category_name") or user.get("category_enum") or "unknown",
        "is_verified": "yes" if user.get("is_verified") else "no",
        "email": email,
        "phone": re.sub(r"\D", "", str(phone)) if phone else "",
        "link_in_bio": user.get("external_url") or "",
        "contact_source": contact_source,
        "data_quality": "enriched",
    }


_OG_RE = re.compile(r'<meta property="og:description" content="([^"]+)"')


async def fetch_via_og(page, handle: str) -> dict | None:
    """
    Fallback for the not-logged-in case: parse the page's og:description, e.g.
    '104K Followers, 812 Following, 1,204 Posts - Neha (@h) on Instagram: "..."'
    Gives a follower count but often no bio. Returns None when Instagram serves
    a login wall instead.
    """
    try:
        await page.goto(f"https://www.instagram.com/{handle}/",
                        wait_until="domcontentloaded", timeout=30_000)
        html = await page.content()
    except Exception:
        return None

    m = _OG_RE.search(html)
    if not m:
        return None
    desc = m.group(1)
    followers, followers_display = followers_from_text(desc)
    if followers < 0:
        return None

    bio_match = re.search(r'on Instagram[:\s]*&quot;(.+)', desc)
    bio = (bio_match.group(1) if bio_match else "").replace("&quot;", "").strip()

    return {
        "bio": bio,
        "followers": followers,
        "followers_display": followers_display,
        "data_quality": "enriched" if bio else "og_only",
    }


# ── SELECTION ─────────────────────────────────────────────────────────────────

def worth_enriching(row: dict) -> bool:
    """
    Skip rows already conclusively out of band — but DO enrich anything whose
    size we could not read, since 'unknown' may well turn out to be in-band.
    """
    try:
        f = int(row.get("followers") or -1)
    except ValueError:
        f = -1
    if f < 0:
        return True
    return MIN_FOLLOWERS <= f <= MAX_FOLLOWERS


# ── MAIN ──────────────────────────────────────────────────────────────────────

async def run(args) -> None:
    if not INPUT_CSV.exists():
        sys.exit(f"! {INPUT_CSV} not found — run `py -3 discover.py` first.")

    with INPUT_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    writer = CreatorWriter(OUTPUT_CSV)
    todo = [
        r for r in rows
        if r.get("handle")
        and not writer.has(r["handle"])
        and (args.all or worth_enriching(r))
    ]
    if args.sample:
        todo = todo[: args.sample]

    print(f"\n=== STAGE 2: ENRICH ===")
    print(f"input   : {INPUT_CSV} ({len(rows)} creators)")
    print(f"to do   : {len(todo)}  (already enriched: {writer.count})")
    print(f"output  : {OUTPUT_CSV}\n")

    if not todo:
        writer.close()
        print("nothing to enrich.")
        return

    upgraded = blocked = failures = 0

    async with async_playwright() as pw:
        context = await launch_hardened_context(pw)
        page = await context.new_page()

        try:
            # Warm the session so cookies are attached to request.get().
            await page.goto("https://www.instagram.com/",
                            wait_until="domcontentloaded", timeout=45_000)
            await human_delay(1.5, 3.0)
            logged_in = await is_logged_in(context)

            if logged_in:
                print("session : LOGGED IN — using the profile API "
                      "(exact counts + business_email)\n")
            else:
                print("session : NOT logged in — falling back to og:description.\n"
                      "          Run `py -3 login.py` once for exact counts and\n"
                      "          the business_email field.\n")

            for i, row in enumerate(todo, 1):
                handle = row["handle"]
                data = (await fetch_via_api(context, handle) if logged_in
                        else await fetch_via_og(page, handle))

                if data is None:
                    failures += 1
                    blocked += 1
                    row["data_quality"] = "blocked"
                    writer.write(row)
                    print(f"[{i}/{len(todo)}] @{handle:<28} blocked/unreadable "
                          f"— kept Stage 1 values")
                    if failures >= MAX_CONSECUTIVE_FAILURES:
                        print("\n! too many consecutive failures — likely rate "
                              "limited. Stopping to protect the account.\n"
                              "  Everything enriched so far is saved. Re-run "
                              "later to resume.")
                        break
                    await human_delay(args.delay, args.delay + 6.0)
                    continue

                failures = 0
                merged = build_row(
                    handle=handle,
                    display_name=data.get("display_name") or row.get("display_name", ""),
                    bio=data.get("bio") or row.get("bio", ""),
                    followers=data.get("followers", -1),
                    followers_display=data.get("followers_display", "unknown"),
                    posts=data.get("posts") or row.get("posts", "unknown"),
                    category=data.get("category") or row.get("category", "unknown"),
                    is_verified=data.get("is_verified") or row.get("is_verified", "unknown"),
                    email=data.get("email") or row.get("email", ""),
                    phone=data.get("phone") or row.get("phone", ""),
                    link_in_bio=data.get("link_in_bio") or row.get("link_in_bio", ""),
                    contact_source=data.get("contact_source", "none"),
                    data_quality=data.get("data_quality", "enriched"),
                    source=row.get("source", ""),
                    search_query=row.get("search_query", ""),
                )
                writer.write(merged)
                upgraded += 1

                flag = "*" if merged["outreach_rank"] in ("HOT", "WARM") else " "
                print(f"[{i}/{len(todo)}] {flag} @{handle:<26} "
                      f"{merged['followers_display']:>9} "
                      f"{merged['outreach_rank']:<6} "
                      f"f={merged['female_confidence']} "
                      f"{merged['niche_tags'][:24]:<24} "
                      f"{merged['email'] or '-'}")

                await human_delay(args.delay, args.delay + 5.0)

        except KeyboardInterrupt:
            print("\n! interrupted — enriched rows are already saved")
        finally:
            writer.close()
            await context.close()

    total = sort_csv_in_place(OUTPUT_CSV)
    print(f"\n--- STAGE 2 DONE ---")
    print(f"enriched : {upgraded}")
    print(f"blocked  : {blocked}  (kept Stage 1 values, marked 'blocked')")
    print(f"CSV rows : {total}  ->  {OUTPUT_CSV}")
    print("\nNext: py -3 report.py rakhi_creators_enriched.csv")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sample", type=int, default=0,
                   help="enrich only the first N pending rows")
    p.add_argument("--all", action="store_true",
                   help="also enrich rows already ruled out by follower count")
    p.add_argument("--delay", type=float, default=4.0,
                   help="minimum seconds between profiles (keep this polite)")
    asyncio.run(run(p.parse_args()))


if __name__ == "__main__":
    main()
