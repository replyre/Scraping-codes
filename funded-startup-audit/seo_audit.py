"""
"SEO kar rahe ya nahi?" — answered from free signals only.

This extends `check_seo()` in gujarat-leads-scraper/scraper.py (ssl / title /
meta-desc / viewport) with the signals that separate "someone set up the site
properly once" from "someone is actively doing SEO work every month":

  content velocity  — sitemap.xml lastmod dates: how many URLs changed in the
                      last 90 days, and how fresh the newest one is. This is the
                      single most honest free signal of ongoing SEO work.
  index surface     — how many URLs the sitemap exposes at all
  blog presence     — a /blog or /resources section that is actually updated
  technical basics  — robots.txt, canonical, H1, OG tags, JSON-LD schema, hreflang
  tooling           — Search Console / Ahrefs / Semrush verification, Yoast/RankMath

Verdict is deliberately three-way, because the middle case is the most common and
the most sellable:
  "No"         — not even the basics
  "Basic only" — set up once, no ongoing content work   <- Innovgeist's opening
  "Yes"        — actively publishing and technically maintained

Every verdict ships with `seo_evidence`, so nobody has to trust the score blindly.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from bs4 import BeautifulSoup

from http_utils import fetch

FRESH_DAYS = 90


def _iso(s: str) -> str:
    m = re.search(r"(20\d\d)-(\d\d)-(\d\d)", s or "")
    return m.group(0) if m else ""


def _sitemap_urls(base: str) -> tuple[list[tuple[str, str]], list[str]]:
    """
    -> ([(url, lastmod)], [notes]). Follows one level of sitemap index nesting
    (capped) so large sites don't turn into a crawl.
    """
    notes: list[str] = []
    entries: list[tuple[str, str]] = []

    robots = fetch(f"{base}/robots.txt", timeout=12, retries=0)
    candidates: list[str] = []
    if robots:
        notes.append("robots.txt present")
        candidates += re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots)
    candidates += [f"{base}/sitemap.xml", f"{base}/sitemap_index.xml",
                   f"{base}/sitemap-index.xml", f"{base}/wp-sitemap.xml"]

    seen: set[str] = set()
    child_budget = 6
    for sm in candidates:
        if sm in seen or len(entries) > 4000:
            continue
        seen.add(sm)
        xml = fetch(sm, timeout=15, retries=0)
        if not xml or "<" not in xml:
            continue
        soup = BeautifulSoup(xml, "xml")

        if soup.find("sitemapindex"):
            children = [l.text.strip() for l in soup.find_all("loc")]
            notes.append(f"sitemap index with {len(children)} child sitemaps")
            # Newest-looking children first — those hold recent content.
            for child in sorted(children, reverse=True)[:child_budget]:
                if child in seen:
                    continue
                seen.add(child)
                cx = fetch(child, timeout=15, retries=0)
                if not cx:
                    continue
                cs = BeautifulSoup(cx, "xml")
                for u in cs.find_all("url"):
                    loc = u.find("loc")
                    lm = u.find("lastmod")
                    if loc:
                        entries.append((loc.text.strip(), _iso(lm.text if lm else "")))
            break

        urls = soup.find_all("url")
        if urls:
            notes.append(f"sitemap.xml with {len(urls)} URLs")
            for u in urls:
                loc = u.find("loc")
                lm = u.find("lastmod")
                if loc:
                    entries.append((loc.text.strip(), _iso(lm.text if lm else "")))
            break

    if not entries:
        notes.append("no usable sitemap")
    return entries, notes


def audit_seo(base_url: str, html: str, seo_tool_hits: list[str]) -> dict:
    """
    base_url       — 'https://domain.com' (no trailing slash)
    html           — homepage HTML (already fetched by the stack auditor)
    seo_tool_hits  — SEO_TOOLS matches from signatures.detect()
    """
    base = base_url.rstrip("/")
    soup = BeautifulSoup(html or "", "lxml")
    ev: list[str] = []
    score = 0

    # ── technical basics (max 35) ───────────────────────────────────────────
    title_el = soup.find("title")
    title = (title_el.get_text(" ").strip() if title_el else "")
    has_title = bool(title)
    desc = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    has_desc = bool(desc and (desc.get("content") or "").strip())
    canonical = bool(soup.find("link", attrs={"rel": re.compile(r"canonical", re.I)}))
    h1s = soup.find_all("h1")
    has_h1 = len(h1s) > 0
    og = bool(soup.find("meta", attrs={"property": re.compile(r"^og:", re.I)}))
    jsonld = soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)})
    schema_types = sorted({t for s in jsonld
                           for t in re.findall(r'"@type"\s*:\s*"([^"]+)"', s.get_text() or "")})
    hreflang = bool(soup.find("link", attrs={"hreflang": True}))
    viewport = bool(soup.find("meta", attrs={"name": re.compile(r"^viewport$", re.I)}))

    imgs = soup.find_all("img")
    alt_ratio = (sum(1 for i in imgs if (i.get("alt") or "").strip()) / len(imgs)) if imgs else 0.0

    for cond, pts, label in [
        (has_title, 5, "title"),
        (has_desc, 6, "meta description"),
        (canonical, 5, "canonical"),
        (has_h1, 4, "H1"),
        (og, 3, "OG tags"),
        (bool(schema_types), 6, f"JSON-LD schema ({', '.join(schema_types[:3])})"),
        (hreflang, 2, "hreflang"),
        (viewport, 2, "mobile viewport"),
        (alt_ratio >= 0.6, 2, f"image alts {alt_ratio:.0%}"),
    ]:
        if cond:
            score += pts
            ev.append(label)
    missing = [l for c, _, l in [
        (has_title, 0, "title"), (has_desc, 0, "meta description"),
        (canonical, 0, "canonical"), (has_h1, 0, "H1"),
        (bool(schema_types), 0, "schema")] if not c]
    if missing:
        ev.append("MISSING: " + ", ".join(missing))

    # ── tooling (max 12) ────────────────────────────────────────────────────
    if seo_tool_hits:
        score += min(12, 4 * len(seo_tool_hits))
        ev.append("tooling: " + ", ".join(seo_tool_hits[:4]))
    else:
        ev.append("no SEO tooling/verification tags")

    # ── index surface + content velocity (max 53) ───────────────────────────
    entries, notes = _sitemap_urls(base)
    ev += notes
    url_count = len(entries)
    if url_count >= 500:
        score += 12
    elif url_count >= 100:
        score += 9
    elif url_count >= 25:
        score += 6
    elif url_count >= 5:
        score += 3

    dated = [d for _, d in entries if d]
    newest = max(dated) if dated else ""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=FRESH_DAYS)).strftime("%Y-%m-%d")
    fresh = sum(1 for d in dated if d >= cutoff)

    if newest:
        ev.append(f"newest sitemap lastmod {newest}")
    if fresh >= 30:
        score += 26
        ev.append(f"{fresh} URLs updated in last {FRESH_DAYS}d — actively publishing")
    elif fresh >= 10:
        score += 18
        ev.append(f"{fresh} URLs updated in last {FRESH_DAYS}d")
    elif fresh >= 3:
        score += 10
        ev.append(f"only {fresh} URLs updated in last {FRESH_DAYS}d — thin content work")
    elif dated:
        score += 2
        ev.append(f"nothing updated in last {FRESH_DAYS}d — SEO looks dormant")
    else:
        ev.append("no lastmod dates — cannot confirm any content activity")

    # Blog / resources section, from the sitemap first (free) then a HEAD-ish GET.
    blog_urls = [u for u, _ in entries
                 if re.search(r"/(blog|resources|insights|articles|news|guides|learn)/", u, re.I)]
    has_blog = bool(blog_urls)
    if not has_blog:
        for path in ("/blog", "/resources", "/insights", "/articles"):
            page = fetch(f"{base}{path}", timeout=10, retries=0)
            if page and len(page) > 2000 and not re.search(r"\b404\b|page not found", page[:3000], re.I):
                has_blog = True
                ev.append(f"blog section at {path} (not in sitemap)")
                break
    if has_blog:
        score += 15
        if blog_urls:
            ev.append(f"{len(blog_urls)} content URLs in sitemap")
    else:
        ev.append("no blog/resources section at all")

    score = max(0, min(100, score))

    # ── verdict ─────────────────────────────────────────────────────────────
    actively_publishing = fresh >= 10 or (has_blog and len(blog_urls) >= 20)
    basics_ok = has_title and has_desc and (canonical or bool(schema_types))

    if score >= 62 and actively_publishing:
        verdict = "Yes"
    elif basics_ok or score >= 30:
        verdict = "Basic only"
    else:
        verdict = "No"

    return {
        "seo_doing": verdict,
        "seo_score": score,
        "seo_evidence": "; ".join(ev)[:900],
        "sitemap_urls": url_count,
        "content_fresh_90d": fresh,
        "newest_content": newest,
        "has_blog": "Yes" if has_blog else "No",
        "schema_types": ", ".join(schema_types[:5]),
        "site_title": re.sub(r"\s+", " ", title)[:150],
    }
