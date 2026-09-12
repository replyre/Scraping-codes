"""
STAGE 1 — Discover Instagram creators from search-engine snippets. No login.

Reads Bing (primary) and optionally Google, extracting Instagram PROFILE results
and parsing the snippet, which contains follower count + display name + bio:

    104K Followers, 812 Following, 1,204 Posts - Neha (@handle) on Instagram:
    "Mom of 2 | festive content 📩 collab@x.com"

Every creator is scored and flushed to the CSV immediately (see creator_writer),
and progress is checkpointed per query, so a captcha or Ctrl+C costs you nothing.

Usage:
    py -3 discover.py --sample 5          # small proof run, prints a table
    py -3 discover.py --tier 1            # highest-yield queries only
    py -3 discover.py --tier 3 --pages 3  # widest sweep, 3 SERP pages/query
    py -3 discover.py --engine both       # Bing + Google (more captchas)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote_plus, unquote, urlparse

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.async_api import async_playwright
from playwright.async_api import TimeoutError as PWTimeout

from browser_utils import (
    _CAPTCHA_MARKERS,
    human_delay,
    launch_hardened_context,
    pause_if_captcha,
)
from creator_writer import (
    MAX_FOLLOWERS,
    MIN_FOLLOWERS,
    CreatorWriter,
    build_row,
    followers_from_text,
    sort_csv_in_place,
    text_after_followers,
)
from queries import build_queries

OUTPUT_CSV = Path("rakhi_creators.csv")
PROGRESS_FILE = Path("discover_progress.json")

# URL path segments that mean "this is not a profile page".
_NOT_PROFILE = {
    "p", "reel", "reels", "tv", "stories", "explore", "accounts", "directory",
    "about", "legal", "developer", "web", "challenge", "s", "graphql", "ar",
    "your_activity", "help", "privacy", "terms", "blog", "creators", "business",
}

# Platform / search-engine accounts that show up via page furniture (a footer
# "follow us on Instagram" link), not via the actual search results.
_BLOCKED_HANDLES = {
    "instagram", "instagramforbusiness", "startpage", "startpage_com", "google",
    "facebook", "meta", "threads", "whatsapp", "youtube", "duckduckgo", "bing",
    "microsoft", "brave", "mojeek", "shop", "creators", "wikipedia",
}

# "Name (@handle) on Instagram" / "Name (@handle) • Instagram"
_HANDLE_IN_TITLE = re.compile(r"\(@([A-Za-z0-9._]{2,30})\)")
# The bio sits after `on Instagram: "` and runs to the closing quote.
_BIO_RE = re.compile(r'on Instagram[:\s]*[""\"]([^""\"]{3,400})', re.IGNORECASE)
_POSTS_RE = re.compile(r"([\d,.]+[KMkm]?)\s*Posts", re.IGNORECASE)


# ── PROGRESS ──────────────────────────────────────────────────────────────────

def load_progress() -> set[str]:
    if PROGRESS_FILE.exists():
        try:
            return set(json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
                       .get("done_queries", []))
        except (json.JSONDecodeError, OSError):
            return set()
    return set()


def save_progress(done: set[str]) -> None:
    PROGRESS_FILE.write_text(
        json.dumps({"done_queries": sorted(done)}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


# ── PARSING ───────────────────────────────────────────────────────────────────

def handle_from_url(url: str) -> str:
    """
    'https://www.instagram.com/nehaslifestyle/?hl=en' -> 'nehaslifestyle'
    Returns '' for posts, reels, and anything that is not a profile.
    """
    if not url:
        return ""
    # Bing wraps some results in a redirect carrying the real URL in `u=`.
    if "bing.com" in url and "u=" in url:
        m = re.search(r"[?&]u=a1([^&]+)", url)
        if m:
            try:
                import base64
                pad = "=" * (-len(m.group(1)) % 4)
                url = base64.b64decode(m.group(1) + pad).decode("utf-8", "ignore")
            except Exception:
                pass
    url = unquote(url)
    host = urlparse(url).netloc.lower()
    if "instagram.com" not in host:
        return ""
    parts = [p for p in urlparse(url).path.split("/") if p]
    if len(parts) != 1:
        return ""
    handle = parts[0].lower()
    if handle in _NOT_PROFILE or handle in _BLOCKED_HANDLES:
        return ""
    if not re.fullmatch(r"[a-z0-9._]{2,30}", handle):
        return ""
    return handle


# Search-engine chrome that appears inside a result block but is not creator text.
_CHROME_RE = re.compile(
    r"(Web results|Translate this page|Instagram photos and videos|"
    r"See Instagram photos and videos from|More posts|Missing:|Show more|"
    r"Instagram\s*[·:]|https?://\S+|www\.instagram\.com|instagram\.com)",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    text = _CHROME_RE.sub(" ", text or "")
    text = text.replace("›", " ").replace("•", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip(" -–—·|:.,").strip()


def display_name(handle: str, title: str, block: str) -> str:
    """
    Recover the creator's real name from whichever shape the engine used:
      'Prerna Vats |Momblogger |Delhi (@momwithjeep111)'  -> 'Prerna Vats'
      'momwithjeep111 - Prerna Vats |Momblogger - Instagram' -> 'Prerna Vats'
      'harika_vasant (@mommys_lilnest)'                   -> 'harika_vasant'
    """
    esc = re.escape(handle)

    # Strongest signal: the text immediately before '(@handle)'.
    m = re.search(rf"([^()\n·›|]{{2,60}})\(@{esc}\)", f"{title} {block}", re.I)
    if m and (name := _clean(m.group(1))):
        return name.split("|")[0].strip() or name

    # Google's 'handle - Real Name - Instagram' title shape.
    m = re.match(rf"\s*{esc}\s*[-–]\s*([^-–|]{{2,60}})", title, re.I)
    if m and (name := _clean(m.group(1))):
        return name

    head = _clean(title.split("(@")[0])
    head = re.sub(r"^.*?Posts\s*[-–—]\s*", "", head)     # drop any stats prefix
    return head.split("|")[0].strip()


def bio_from_block(handle: str, title: str, block: str) -> str:
    """
    The bio sits after the follower count in a modern result block, or after
    '(@handle)' when no count is shown. Returns cleaned text, '' if nothing.
    """
    after = text_after_followers(block)
    if after is None:
        m = re.search(rf"\(@{re.escape(handle)}\)", block, re.I)
        after = block[m.end():] if m else block
    bio = _clean(after)
    # Strip a leading repeat of the handle/name, which engines often echo.
    bio = re.sub(rf"^{re.escape(handle)}\b[\s|:-]*", "", bio, flags=re.I)
    return bio[:400].strip()


def parse_result(url: str, title: str, block: str, query: str,
                 source: str) -> dict | None:
    """Turn one SERP result into a scored creator row, or None if unusable."""
    handle = handle_from_url(url)
    if not handle:
        # Some engines link through a redirect; the handle may still be in text.
        m = _HANDLE_IN_TITLE.search(title or "")
        if not m:
            return None
        handle = m.group(1).lower()

    text = f"{title} {block}"
    followers, followers_display = followers_from_text(text)
    posts_match = _POSTS_RE.search(text)

    return build_row(
        handle=handle,
        display_name=display_name(handle, title, block),
        bio=bio_from_block(handle, title, block),
        followers=followers,
        followers_display=followers_display,
        posts=posts_match.group(1) if posts_match else "unknown",
        data_quality="serp_only",
        source=source,
        search_query=query,
    )


# ── SERP SCRAPING ─────────────────────────────────────────────────────────────

# ── ENGINES ───────────────────────────────────────────────────────────────────
# Verified 2026-08-14 with debug_engines.py:
#   startpage — 11 profiles, honours site:, no captcha (Google results, proxied)
#   google    — 10 profiles, honours site:, occasional captcha (we pause for it)
#   bing      —  0 profiles: SILENTLY IGNORES site:instagram.com. Do not use.
#   ddg / mojeek / brave — 0 profiles (no site: support, or bot challenge)
# Order matters: with `--engine both` these are tried in sequence, so the more
# productive engine goes first and the other one catches its bot-walls.
ENGINES = {
    "google": "https://www.google.com/search?q={q}&num=20&start={start}&hl=en",
    "startpage": "https://www.startpage.com/sp/search?query={q}&page={pg1}",
}

# One selector-agnostic reader for every engine: take each Instagram anchor plus
# its nearest containing result block. This survives markup changes that would
# break per-engine CSS selectors (and it is what the diagnostic proved works).
_READ_JS = """() =>
    Array.from(document.querySelectorAll('a[href]'))
        .filter(a => a.href.includes('instagram.com'))
        .map(a => {
            const block = a.closest(
                'li, article, div.result, div.w-gl__result, div[data-hveid], tr'
            ) || a.parentElement;
            return [a.href, a.innerText || '', block ? block.innerText : ''];
        })
"""


async def _read_results(page, engine: str) -> list[tuple[str, str, str]]:
    """
    Read the result list, tolerating the redirect engines fire just after load
    (which destroys the JS execution context and makes a naive evaluate throw).
    """
    try:
        await page.wait_for_selector("a[href*='instagram.com']", timeout=15_000)
    except Exception:
        pass                                    # may genuinely be zero results

    for attempt in range(3):
        try:
            return await page.evaluate(_READ_JS)
        except Exception as exc:
            if "context was destroyed" not in str(exc) and attempt == 2:
                raise
            await page.wait_for_timeout(1_500)  # let the redirect settle
    return []


def _serp_url(engine: str, query: str, page_index: int) -> str:
    return ENGINES[engine].format(
        q=quote_plus(query), pg1=page_index + 1, start=page_index * 10
    )


class BotWalled(Exception):
    """Raised in unattended mode so the caller can fail over to another engine."""


async def looks_blocked(page) -> bool:
    """Captcha / bot-wall check that does NOT prompt — for unattended runs."""
    try:
        body = (await page.inner_text("body")).lower()
    except Exception:
        return False
    return any(marker in body for marker in _CAPTCHA_MARKERS)


async def scrape_query(page, engine: str, query: str, pages: int,
                       writer: CreatorWriter, stats: dict,
                       unattended: bool = False) -> int:
    """Scrape one query across `pages` SERP pages. Returns rows written."""
    written = 0
    for page_index in range(pages):
        try:
            await page.goto(_serp_url(engine, query, page_index),
                            wait_until="load", timeout=45_000)
        except PWTimeout:
            print(f"    ! timeout on {engine} page {page_index + 1}")
            continue
        except Exception as exc:
            # ERR_ABORTED etc. — the engine bounced us. Skip, don't crash the run.
            print(f"    ! {engine} nav failed: {type(exc).__name__}")
            continue

        if unattended:
            if await looks_blocked(page):
                stats["blocked_pages"] += 1
                # Signal the caller so it can retry this query on another
                # engine rather than losing it entirely.
                raise BotWalled(engine)
        else:
            await pause_if_captcha(page)
        await human_delay(1.5, 3.5)

        try:
            results = await _read_results(page, engine)
        except Exception as exc:
            print(f"    ! could not read results: {type(exc).__name__}")
            continue

        if not results:
            break                      # no more pages for this query

        new_this_page = 0
        for url, title, snippet in results:
            stats["results_seen"] += 1
            row = parse_result(url, title, snippet, query, engine)
            if row is None:
                continue
            if writer.has(row["handle"]):
                stats["dupes"] += 1
                continue
            if writer.write(row):
                written += 1
                new_this_page += 1
                stats[row["outreach_rank"]] = stats.get(row["outreach_rank"], 0) + 1
                if row["email"]:
                    stats["with_email"] += 1
                flag = "*" if row["outreach_rank"] in ("HOT", "WARM") else " "
                print(f"   {flag} @{row['handle']:<28} "
                      f"{row['followers_display']:>8} "
                      f"{row['outreach_rank']:<6} "
                      f"f={row['female_confidence']} "
                      f"{row['email'] or '-'}")

        if new_this_page == 0 and page_index > 0:
            break                      # page added nothing new; stop paging

    return written


# ── MAIN ──────────────────────────────────────────────────────────────────────

async def run(args) -> None:
    queries = build_queries(args.tier)
    done = set() if args.fresh else load_progress()
    pending = [q for q in queries if q not in done]

    if args.max_queries:
        pending = pending[: args.max_queries]

    engines = list(ENGINES) if args.engine == "both" else [args.engine]

    writer = CreatorWriter(OUTPUT_CSV)
    start_count = writer.count
    stats = {"results_seen": 0, "dupes": 0, "with_email": 0, "blocked_pages": 0}
    qualifying = 0

    print(f"\n=== STAGE 1: DISCOVER ===")
    print(f"engines : {', '.join(engines)}")
    print(f"queries : {len(pending)} pending of {len(queries)} (tier {args.tier})")
    print(f"output  : {OUTPUT_CSV}  (already holds {writer.count} creators)")
    if args.sample:
        print(f"mode    : SAMPLE — stopping at {args.sample} qualifying creators")
    print()

    async with async_playwright() as pw:
        context = await launch_hardened_context(pw)
        page = await context.new_page()

        try:
            for i, query in enumerate(pending, 1):
                short = query.replace("site:instagram.com ", "") \
                             .replace('"Followers" "on Instagram" ', "")
                print(f"[{i}/{len(pending)}] {short}")

                # Try each engine in turn. In unattended mode a bot-wall makes us
                # fail over to the next engine instead of dropping the query —
                # Google and Startpage rarely wall at the same moment.
                for attempt, engine in enumerate(engines):
                    try:
                        await scrape_query(page, engine, query, args.pages,
                                           writer, stats, args.unattended)
                        break
                    except BotWalled:
                        remaining = len(engines) - attempt - 1
                        print(f"    ! {engine} bot-wall — "
                              + (f"retrying on {engines[attempt + 1]}"
                                 if remaining else "query lost"))
                        # Back off before touching another engine.
                        await human_delay(8.0, 15.0)

                done.add(query)
                save_progress(done)

                qualifying = sum(stats.get(r, 0) for r in ("HOT", "WARM", "COLD"))
                if args.sample and qualifying >= args.sample:
                    print(f"\n  sample target reached "
                          f"({qualifying} qualifying creators)")
                    break

                await human_delay(args.delay, args.delay + 4.0)
        except KeyboardInterrupt:
            print("\n! interrupted — everything scraped so far is already in the CSV")
        finally:
            writer.close()
            await context.close()

    total = sort_csv_in_place(OUTPUT_CSV)
    print(f"\n--- STAGE 1 DONE ---")
    print(f"SERP results scanned : {stats['results_seen']}")
    print(f"new creators written : {writer.count - start_count}")
    print(f"  HOT   : {stats.get('HOT', 0)}")
    print(f"  WARM  : {stats.get('WARM', 0)}")
    print(f"  COLD  : {stats.get('COLD', 0)}  (in-band, no contact yet)")
    print(f"  REJECT: {stats.get('REJECT', 0)}  (out of {MIN_FOLLOWERS:,}"
          f"-{MAX_FOLLOWERS:,} band, or size unreadable)")
    print(f"with email in bio    : {stats['with_email']}")
    print(f"duplicates skipped   : {stats['dupes']}")
    if stats["blocked_pages"]:
        print(f"bot-walled pages     : {stats['blocked_pages']}  "
              f"<- re-run WITHOUT --unattended to solve these and recover them")
    print(f"CSV rows total       : {total}  ->  {OUTPUT_CSV}")
    print("\nNext: py -3 enrich.py   (exact follower counts + business_email)")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tier", type=int, default=2, choices=[1, 2, 3],
                   help="query breadth (1=best hit rate, 3=widest)")
    p.add_argument("--pages", type=int, default=2,
                   help="SERP pages per query")
    p.add_argument("--engine", default="both",
                   choices=["google", "startpage", "both"],
                   help="'both' tries Google then fails over to Startpage on a "
                        "bot-wall. Bing is unusable: it ignores site:")
    p.add_argument("--max-queries", type=int, default=0,
                   help="cap queries this run (0 = no cap)")
    p.add_argument("--sample", type=int, default=0,
                   help="stop after N qualifying creators (proof run)")
    p.add_argument("--fresh", action="store_true",
                   help="ignore saved progress and re-run every query")
    p.add_argument("--delay", type=float, default=2.5,
                   help="minimum seconds between queries; raise it if the "
                        "engines start bot-walling")
    p.add_argument("--unattended", action="store_true",
                   help="skip bot-walled pages instead of pausing for you to "
                        "solve them (for overnight runs; lower yield)")
    asyncio.run(run(p.parse_args()))


if __name__ == "__main__":
    main()
