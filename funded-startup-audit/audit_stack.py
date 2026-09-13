"""
STAGE 4 — the core audit. Answers all four of Rahul's questions per company.

WHY PLAYWRIGHT AND NOT A PLAIN FETCH
------------------------------------
On a modern site almost nothing is in the HTML source. GA4, the Meta pixel, VWO,
Hotjar — they are injected at RUNTIME by Google Tag Manager. A `requests.get()`
sees the GTM snippet and nothing else, which would report "GTM only, no ads, no
CRO" for a company spending lakhs a month. So each site is opened in a real
browser and EVERY NETWORK REQUEST is recorded; the request log is the evidence.

Two details that matter for accuracy:
  1. the cookie banner is accepted (consent-gated tags never fire otherwise)
  2. the page is given a few seconds after network-idle for late tags

Pages visited: homepage + a few high-tag-density paths (/pricing, /contact,
/blog, /products) — checkout-ish and form pages carry conversion tags the
homepage does not.

Output: stack_audit.csv, one row flushed to disk per company.

Run:  py -3 audit_stack.py [--limit N] [--only DOMAIN] [--headless]
"""

from __future__ import annotations

import argparse
import asyncio
import re
from datetime import datetime, timezone

from browser_utils import human_delay
from seo_audit import audit_seo
from signatures import DEEP_ANALYTICS, REAL_TESTING, REPLAY_TOOLS, detect
from store import HERE, CsvStore, load_rows, log

IN_CSV = HERE / "companies_sites.csv"
OUT = HERE / "stack_audit.csv"

FIELDNAMES = [
    "company", "domain", "website", "geo", "round", "amount_usd", "amount_inr",
    "amount_text", "funded_date", "investors",
    # Q1 media buying
    "ad_platforms", "ad_platform_count",
    # Q2 analytics
    "analytics_tools", "has_deep_analytics",
    # Q3 SEO
    "seo_doing", "seo_score", "sitemap_urls", "content_fresh_90d",
    "newest_content", "has_blog", "schema_types", "seo_evidence",
    # Q4 CRO
    "cro_doing", "cro_score", "cro_tools", "cro_evidence",
    # context
    "site_title", "pages_checked", "audit_status", "audited_at",
    "resolve_status", "confidence", "source_url", "publisher", "headline",
]

EXTRA_PATHS = ["/pricing", "/contact", "/blog", "/products", "/about"]

# Cookie-consent accept buttons, in the wording these banners actually use.
CONSENT_SELECTORS = [
    "#onetrust-accept-btn-handler",
    "button#accept-cookies", "button.accept-cookies",
    "[aria-label*='accept' i]", "[data-testid*='accept' i]",
    "button:has-text('Accept all')", "button:has-text('Accept All')",
    "button:has-text('Allow all')", "button:has-text('I agree')",
    "button:has-text('Got it')", "button:has-text('Accept')",
    "button:has-text('Agree')", "button:has-text('OK')",
]


async def _accept_consent(page) -> bool:
    for sel in CONSENT_SELECTORS:
        try:
            el = page.locator(sel).first
            if await el.count() and await el.is_visible(timeout=800):
                await el.click(timeout=1500)
                await human_delay(0.8, 0.3)
                return True
        except Exception:
            continue
    return False


async def collect_evidence(ctx, website: str, extra_paths: list[str]) -> dict:
    """
    Visit the site and return the combined evidence blob plus the homepage HTML.
    Never raises — an unreachable site returns status='unreachable'.
    """
    requests_seen: list[str] = []
    page = await ctx.new_page()
    page.on("request", lambda r: requests_seen.append(r.url))

    home_html = ""
    visited: list[str] = []
    inline_scripts: list[str] = []
    cookie_names: list[str] = []
    status = "ok"

    try:
        try:
            await page.goto(website, timeout=45000, wait_until="domcontentloaded")
        except Exception:
            # Retry once over http — some small sites still redirect oddly on https.
            await page.goto(website.replace("https://", "http://"),
                            timeout=30000, wait_until="domcontentloaded")
        visited.append(website)
        await _accept_consent(page)
        try:
            await page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        await human_delay(4.0, 1.0)          # let late/consent-gated tags fire

        home_html = await page.content()
        inline_scripts.append(" ".join(
            await page.eval_on_selector_all("script:not([src])", "els => els.map(e => e.textContent || '')")
        ))
        cookie_names = [c["name"] for c in await ctx.cookies()]

        for path in extra_paths:
            try:
                await page.goto(website.rstrip("/") + path, timeout=25000,
                                wait_until="domcontentloaded")
                await human_delay(2.0, 0.6)
                visited.append(path)
                inline_scripts.append(" ".join(
                    await page.eval_on_selector_all(
                        "script:not([src])", "els => els.map(e => e.textContent || '')")
                ))
            except Exception:
                continue          # missing page is normal, not an error

    except Exception as exc:
        status = f"unreachable ({type(exc).__name__})"
    finally:
        try:
            await page.close()
        except Exception:
            pass

    haystack = "\n".join([
        "\n".join(requests_seen),
        "\n".join(inline_scripts),
        home_html,
        " ".join(cookie_names),
    ])
    return {"haystack": haystack, "home_html": home_html,
            "requests": len(requests_seen), "visited": visited, "status": status}


# ── CRO VERDICT ─────────────────────────────────────────────────────────────


def audit_cro(cro_hits: list[str], home_html: str, sitemap_urls: int) -> dict:
    """
    Tool presence is the main signal; structural signals catch teams doing CRO
    by hand (dedicated landing pages, short forms, repeated CTAs, exit intent).
    """
    ev: list[str] = []
    score = 0

    testing = [t for t in cro_hits if t in REAL_TESTING]
    replay = [t for t in cro_hits if t in REPLAY_TOOLS]
    other = [t for t in cro_hits if t not in REAL_TESTING and t not in REPLAY_TOOLS]

    if testing:
        score += 45
        ev.append("A/B testing: " + ", ".join(testing))
    else:
        ev.append("no A/B testing tool")
    if replay:
        score += 22
        ev.append("session replay/heatmaps: " + ", ".join(replay))
    else:
        ev.append("no heatmap/session-replay tool")
    if other:
        score += min(15, 5 * len(other))
        ev.append("conversion widgets: " + ", ".join(other[:5]))

    html = home_html or ""
    low = html.lower()

    # Structural signals.
    forms = re.findall(r"<form\b", low)
    inputs = re.findall(r"<input\b(?![^>]*type=[\"']hidden)", low)
    if forms:
        score += 4
        ev.append(f"{len(forms)} form(s), ~{len(inputs)} visible field(s)")
        if len(inputs) <= 4:
            score += 4
            ev.append("short form (conversion-optimised)")
    else:
        ev.append("no form on homepage")

    ctas = len(re.findall(
        r"(get started|book a demo|request a demo|start free|sign up|"
        r"talk to sales|contact sales|buy now|add to cart|try free|"
        r"get quote|schedule a call)", low))
    if ctas >= 4:
        score += 6
        ev.append(f"{ctas} CTA instances (repeated CTA pattern)")
    elif ctas >= 1:
        score += 3
        ev.append(f"{ctas} CTA instance(s)")
    else:
        ev.append("no clear CTA on homepage")

    if re.search(r"(exit-?intent|mouseleave|beforeunload)", low):
        score += 4
        ev.append("exit-intent handler")
    if re.search(r"(testimonial|trusted by|case stud|review|rated \d|as seen)", low):
        score += 4
        ev.append("social proof block")
    if re.search(r"(urgency|limited time|only \d+ left|countdown|offer ends)", low):
        score += 3
        ev.append("urgency element")

    score = max(0, min(100, score))
    if testing and (replay or score >= 60):
        verdict = "Yes"
    elif testing or replay or score >= 30:
        verdict = "Partial"
    else:
        verdict = "No"

    return {"cro_doing": verdict, "cro_score": score,
            "cro_tools": ", ".join(cro_hits), "cro_evidence": "; ".join(ev)[:900]}


# ── MAIN ────────────────────────────────────────────────────────────────────


async def audit_one(ctx, row: dict, extra_paths: list[str]) -> dict:
    website = row.get("website", "").strip()
    out = dict(row)
    out["audited_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")

    if not website:
        out.update({"audit_status": "no website resolved", "pages_checked": 0,
                    "ad_platforms": "", "ad_platform_count": 0,
                    "analytics_tools": "", "has_deep_analytics": "",
                    "seo_doing": "", "cro_doing": ""})
        return out

    ev = await collect_evidence(ctx, website, extra_paths)
    if ev["status"] != "ok" and not ev["home_html"]:
        out.update({"audit_status": ev["status"], "pages_checked": 0,
                    "ad_platforms": "", "ad_platform_count": 0,
                    "analytics_tools": "", "has_deep_analytics": "",
                    "seo_doing": "", "cro_doing": ""})
        return out

    hits = detect(ev["haystack"])
    ads = hits["ads"]
    analytics = hits["analytics"]

    seo = audit_seo(website, ev["home_html"], hits["seo_tools"])
    cro = audit_cro(hits["cro"], ev["home_html"], seo["sitemap_urls"])

    out.update({
        "ad_platforms": ", ".join(ads),
        "ad_platform_count": len(ads),
        "analytics_tools": ", ".join(analytics),
        "has_deep_analytics": "Yes" if any(a in DEEP_ANALYTICS for a in analytics) else "No",
        "pages_checked": len(ev["visited"]),
        "audit_status": ev["status"],
    })
    out.update(seo)
    out.update(cro)
    # Prefer the live page title over whatever Stage 3 recorded.
    out["site_title"] = seo.get("site_title") or row.get("site_title", "")
    return out


async def run(args) -> None:
    from playwright.async_api import async_playwright
    from browser_utils import launch_hardened_context

    rows = load_rows(IN_CSV)
    if not rows:
        log(f"No input — run resolve_sites.py first ({IN_CSV.name} is empty).")
        return
    if args.only:
        rows = [r for r in rows
                if args.only.lower() in (r.get("domain", "") + r.get("company", "")).lower()]
    if args.with_site_only:
        rows = [r for r in rows if r.get("website")]

    extra_paths = [] if args.fast else EXTRA_PATHS
    log(f"STAGE 4 — auditing stack for {len(rows)} company(ies)")
    log(f"  pages per company: homepage + {len(extra_paths)} extra")
    store = CsvStore(OUT, FIELDNAMES, key_field="company")
    log(f"  {len(store._keys)} already audited — skipped\n")

    pw = await async_playwright().start()
    ctx = await launch_hardened_context(pw)
    try:
        for i, row in enumerate(rows, 1):
            if store.done(row["company"]):
                continue
            res = await audit_one(ctx, row, extra_paths)
            store.append(res)          # flushed before the next site is opened
            log(f"  [{i}/{len(rows)}] {row['company'][:24]:24} {row.get('domain','')[:26]:26} "
                f"ads={res.get('ad_platform_count', 0)} "
                f"an={len((res.get('analytics_tools') or '').split(', ')) if res.get('analytics_tools') else 0} "
                f"seo={res.get('seo_doing') or '-'} cro={res.get('cro_doing') or '-'} "
                f"{'' if res.get('audit_status') == 'ok' else '[' + str(res.get('audit_status')) + ']'}")
            if args.limit and store.written >= args.limit:
                log(f"  limit reached ({args.limit})")
                break
    except KeyboardInterrupt:
        log("\n  interrupted — audited rows are already saved")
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
    ap.add_argument("--only", default=None, help="single company or domain substring")
    ap.add_argument("--fast", action="store_true", help="homepage only, no extra paths")
    ap.add_argument("--with-site-only", action="store_true", default=True,
                    help="skip rows with no resolved website (default)")
    asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    main()
