"""
STAGE 2 — turn raw funding headlines into one clean row per funded company.

Pure rules + regex, no LLM and no paid API. Funding headlines are formulaic, so
this works well, but it is deliberately CONSERVATIVE: a headline it cannot parse
confidently is dropped or flagged rather than guessed at, because a wrong company
name silently poisons every later stage (wrong website -> wrong stack audit).

What gets thrown away, and why it matters:
  - roundups ("Funding and acquisitions this week", "daily roundup") — many
    companies in one headline, no single subject to audit
  - M&A, IPOs, and VC funds raising their own corpus — not startup funding
  - "in talks to raise" / "plans to raise" — not funded yet
  - social-media publishers (Instagram/LinkedIn reposts) — unreliable text

Input:  funding_raw.csv      Output: companies.csv
Run:    py -3 extract_companies.py [--limit N]
"""

from __future__ import annotations

import argparse
import re
from datetime import datetime, timedelta, timezone

from http_utils import fetch, polite_sleep
from store import HERE, CsvStore, load_rows, log, norm_key

IN_CSV = HERE / "funding_raw.csv"
OUT = HERE / "companies.csv"

FIELDNAMES = [
    "company", "round", "amount_usd", "amount_inr", "amount_text",
    "funded_date", "investors", "geo", "confidence", "source_url",
    "publisher", "headline",
]

USD_INR = 88.0  # rough; only used so both columns are always populated

# \b on BOTH sides is essential: without it `bags?` matches inside brand names
# ("Multibagg AI" -> parsed as company "Multi"), which silently corrupts the row.
RAISE = r"\b(?:raises?|raised|bags?|bagged|secures?|secured|nets?|netted|mops\s+up|" \
        r"closes?|closed|picks?\s+up|lands?|landed|pockets?|garners?|receives?)\b"

# ── REJECTION FILTERS ───────────────────────────────────────────────────────

ROUNDUP = re.compile(
    r"(funding and acquisitions|daily roundup|round-?up|funding wrap|this week|"
    r"funding galore|weekly|top \d+|startups? (?:raised|raise)\b|as many as|"
    r"deals? of the|month in review|year in review|h[12] 20\d\d|q[1-4] 20\d\d|"
    r"climbs to|declines? to|totall?ed|so far in)", re.I)

NOT_FUNDING = re.compile(
    r"(acquires?|acquisition|acquired|merges?|merger|takeover|stake sale|"
    r"\bipo\b|files? drhp|drhp|lists? on|listing|delist|"
    r"\bstake\b|shareholding|buys? (?:in|into)|invests? in|"
    r"in talks|plans? to raise|to raise|may raise|eyeing|looking to raise|"
    r"set to raise|nears? (?:deal|funding)|reportedly rais|"
    r"\bfund (?:i{1,3}|iv|v)\b|maiden fund|closes? .{0,20}\bfund\b|launches? .{0,20}\bfund\b|"
    r"corpus|\bvc firm\b|\blp\b|marks? first close|first close of|"
    r"revenue|profit|loss(?:es)?|valuation cut|layoffs?|shuts? down|insolvency)", re.I)

SOCIAL_PUBLISHERS = re.compile(
    r"(instagram|linkedin|facebook|youtube|reddit|twitter|x\.com|threads|medium)", re.I)

# ── NAME CLEANUP ────────────────────────────────────────────────────────────
# Headlines routinely bolt a sector/geo descriptor onto the front of the name:
#   "Fintech Startup Oolka Raises ..."      -> Oolka
#   "Bengaluru-based startup Reo.Dev has raised ..." -> Reo.Dev
#   "AI startup Unframe raises ..."         -> Unframe
# Strategy: strip everything up to and including the last descriptor keyword.

_DESC_WORDS = (r"startup|start-up|company|platform|firm|brand|marketplace|"
               r"unicorn|soonicorn|venture|maker|manufacturer|provider|based|"
               r"major|player|giant|aggregator|operator|retailer|developer|"
               r"network|chain|label|studio")
# GREEDY (.*) so the LAST descriptor wins — "Hyderabad-based space tech startup
# Cosmoserve Space" must strip through "startup", not stop at "based".
DESCRIPTOR_TAIL = re.compile(rf"^.*\b(?:{_DESC_WORDS})s?\b[\s:,-]*", re.I)
# Non-greedy fallback, used when the greedy strip eats the name itself
# (e.g. "Foo Studios raises ..." where the brand contains a descriptor word).
DESCRIPTOR_TAIL_LAZY = re.compile(rf"^.*?\b(?:{_DESC_WORDS})s?\b[\s:,-]*", re.I)

SECTOR_PREFIX = re.compile(
    r"^(?:ai|ml|genai|saas|b2b|b2c|d2c|dtc|fintech|insurtech|healthtech|medtech|"
    r"edtech|agritech|foodtech|deeptech|cleantech|climatetech|proptech|legaltech|"
    r"hrtech|traveltech|spacetech|femtech|retailtech|logistics?|mobility|ev|"
    r"gaming|crypto|web3|quick commerce|q-commerce|e-?commerce|beauty|fashion|"
    r"consumer|enterprise|indian|india's|us-based|uk-based|global|homegrown|"
    r"bengaluru|bangalore|mumbai|delhi|gurugram|gurgaon|noida|pune|chennai|"
    r"hyderabad|ahmedabad|jaipur|kolkata|kochi|indore|surat)"
    r"(?:-?based)?[\s:,-]+", re.I)

LEAD_JUNK = re.compile(r"^(?:exclusive|breaking|just in|update|report)[\s:,-]+", re.I)

INDIA_HINT = re.compile(
    r"\b(india|indian|bengaluru|bangalore|mumbai|delhi|ncr|gurugram|gurgaon|noida|"
    r"pune|chennai|hyderabad|ahmedabad|jaipur|kolkata|kochi|indore|surat|"
    r"₹|inr|\bcr\b|crore|lakh)\b", re.I)

INDIAN_PUBLISHERS = re.compile(
    r"(entrackr|inc42|vccircle|yourstory|economic times|et tech|ettech|moneycontrol|"
    r"livemint|mint|business standard|financial express|businessline|cnbctv18|"
    r"techcircle|indiatimes|entrepreneur india|startupstory|the arc|bw business)", re.I)

ROUND_PAT = re.compile(
    # "pre seed" (with a space) is common and must not fall through to plain "seed".
    r"\b(pre[\s-]?seed|seed(?:\s+round|\s+funding)?|pre[\s-]?series\s+[a-e]|"
    r"series\s+[a-j](?:\d)?|bridge(?:\s+round)?|angel(?:\s+round)?|"
    r"growth(?:\s+round)?|extension(?:\s+round)?|pre-?ipo|"
    r"venture debt|debt(?:\s+funding|\s+round)?|strategic(?:\s+round)?)\b", re.I)

AMOUNT_PAT = re.compile(
    r"(?:(?P<cur>[$₹€£]|usd|inr|rs\.?|eur|gbp)\s*)?"
    r"(?P<num>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>mn|m\b|million|bn|b\b|billion|k\b|thousand|cr\b|crore|lakh|lakhs|lac)"
    r"(?:\s*(?P<cur2>usd|inr|dollars?|rupees?))?", re.I)

INVESTOR_PAT = re.compile(
    r"\b(?:led by|co-?led by|backed by|from|participation from)\s+"
    r"(?P<inv>[A-Z][\w.&'’-]*(?:\s+[A-Z0-9][\w.&'’-]*){0,4}"
    r"(?:\s*(?:,|and|&)\s*[A-Z][\w.&'’-]*(?:\s+[A-Z0-9][\w.&'’-]*){0,3})*)")


def parse_amount(title: str) -> tuple[str, str, str]:
    """-> (amount_usd, amount_inr, amount_text). Empty strings when undisclosed."""
    m = AMOUNT_PAT.search(title)
    if not m:
        return "", "", ""
    num = float(m.group("num").replace(",", ""))
    unit = (m.group("unit") or "").lower().rstrip(".")
    cur = (m.group("cur") or m.group("cur2") or "").lower()

    mult = {"k": 1e3, "thousand": 1e3, "mn": 1e6, "m": 1e6, "million": 1e6,
            "bn": 1e9, "b": 1e9, "billion": 1e9,
            "cr": 1e7, "crore": 1e7, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5}
    value = num * mult.get(unit, 1)

    # cr / lakh are always rupees, whatever symbol was used.
    is_inr = unit in ("cr", "crore", "lakh", "lakhs", "lac") or \
        cur in ("₹", "inr", "rs", "rs.", "rupees", "rupee")
    if is_inr:
        inr, usd = value, value / USD_INR
    else:
        usd, inr = value, value * USD_INR

    return f"{usd:.0f}", f"{inr:.0f}", m.group(0).strip()


def parse_round(title: str) -> str:
    m = ROUND_PAT.search(title)
    if not m:
        return ""
    r = re.sub(r"\s+", " ", m.group(1)).strip().lower()
    r = r.replace("round", "").replace("funding", "").strip()
    r = re.sub(r"^pre[\s-]?seed$", "pre-Seed", r)
    # Normalise to "Series A" / "pre-Series A" — uppercase the series letter.
    m2 = re.match(r"^(pre[\s-]?)?series\s+([a-j])(\d?)$", r)
    if m2:
        prefix = "pre-Series " if m2.group(1) else "Series "
        return f"{prefix}{m2.group(2).upper()}{m2.group(3)}"
    return r.title() if r and r[0].islower() and r != "pre-Seed" else r


def parse_investors(title: str) -> str:
    m = INVESTOR_PAT.search(title)
    if not m:
        return ""
    inv = re.sub(r"\s+", " ", m.group("inv")).strip(" ,&")
    # Trim trailing sentence continuation the greedy match may have swallowed.
    inv = re.split(r"\s+(?:To|For|As|After|In|With|At)\s+", inv)[0]
    return inv[:120]


def clean_company(blob: str) -> str:
    """The subject of the headline, stripped of sector/geo descriptors."""
    name = blob.strip()
    name = LEAD_JUNK.sub("", name)
    # Drop a leading clause: "After X, Foo raises..." / "Exclusive: Foo raises..."
    if "," in name and len(name.split(",")[0].split()) > 3:
        name = name.split(",", 1)[1].strip()
    if DESCRIPTOR_TAIL.search(name):
        stripped = DESCRIPTOR_TAIL.sub("", name).strip(" –-:,·|\"'“”")
        if len(stripped) < 2:
            # Greedy strip removed everything — the descriptor word was part of
            # the brand name. Retry with the lazy pattern.
            stripped = DESCRIPTOR_TAIL_LAZY.sub("", name).strip(" –-:,·|\"'“”")
        name = stripped if len(stripped) >= 2 else name
    for _ in range(3):
        new = SECTOR_PREFIX.sub("", name)
        if new == name:
            break
        name = new
    name = re.sub(r"\b(?:has|have|had|just|now|again|finally)\b\s*$", "", name, flags=re.I)
    name = name.strip(" –-:,·|\"'“”")
    # Keep it to a plausible brand length; long tails are leftover prose.
    if len(name.split()) > 6:
        name = " ".join(name.split()[-4:])
    return name.strip()


BAD_NAME = re.compile(
    r"^(?:this|these|the|it|they|its|his|her|their|new|another|two|three|"
    r"several|many|more|most|some|few|all)\b", re.I)


def name_is_sane(name: str) -> bool:
    if not name or len(name) < 2 or len(name) > 60:
        return False
    if BAD_NAME.match(name):
        return False
    if re.search(r"\bstartups\b", name, re.I):     # plural = roundup leftover
        return False
    if not re.search(r"[A-Za-z]", name):
        return False
    if len(name.split()) > 5:
        return False
    return True


def geo_of(row: dict, title: str) -> str:
    if INDIAN_PUBLISHERS.search(row.get("publisher", "")):
        return "IN"
    if INDIA_HINT.search(title) or INDIA_HINT.search(row.get("snippet", "")):
        return "IN"
    return "GLOBAL"


def parse_headline(row: dict) -> dict | None:
    title = re.sub(r"\s+", " ", row.get("title", "")).strip()
    if not title:
        return None
    if SOCIAL_PUBLISHERS.search(row.get("publisher", "")):
        return None
    if ROUNDUP.search(title) or NOT_FUNDING.search(title):
        return None

    m = re.search(RAISE, title, re.I)
    if not m or m.start() == 0:
        return None

    company = clean_company(title[: m.start()])
    if not name_is_sane(company):
        return None

    tail = title[m.end():]
    usd, inr, amount_text = parse_amount(tail or title)
    rnd = parse_round(tail) or parse_round(title)

    # No round label AND no amount = probably not a funding announcement at all.
    if not rnd and not amount_text:
        return None

    confidence = "high"
    if not rnd or not amount_text:
        confidence = "medium"
    if len(company.split()) >= 4 or company.islower():
        confidence = "low"

    return {
        "company": company,
        "round": rnd,
        "amount_usd": usd,
        "amount_inr": inr,
        "amount_text": amount_text,
        "funded_date": row.get("published_date", ""),
        "investors": parse_investors(title),
        "geo": geo_of(row, title),
        "confidence": confidence,
        "source_url": row.get("url", ""),
        "publisher": row.get("publisher", ""),
        "headline": title,
    }


_DATE_META = re.compile(
    r'(?:article:published_time|datePublished|"datePublished"\s*:)\s*["\':=]*\s*'
    r'"?(20\d\d-\d\d-\d\d)', re.I)


def fetch_published_date(url: str) -> str:
    """
    Publisher LISTING pages give a headline but no date, and their article URLs
    have no /YYYY/MM/ path either — which left funded_date blank on exactly the
    rows Rahul filters by. Read it from the article's own metadata instead
    (og article:published_time / JSON-LD datePublished). One request per undated
    row, so it is opt-out via --no-fill-dates.
    """
    html = fetch(url, timeout=18, retries=1)
    if not html:
        return ""
    m = _DATE_META.search(html)
    return m.group(1) if m else ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--days", type=int, default=400,
                    help="drop announcements older than this")
    ap.add_argument("--min-confidence", choices=["low", "medium", "high"], default="low")
    ap.add_argument("--no-fill-dates", action="store_true",
                    help="skip the extra fetch that recovers missing funded_date")
    args = ap.parse_args()

    raw = load_rows(IN_CSV)
    if not raw:
        log(f"No input — run funding_discovery.py first ({IN_CSV.name} is empty).")
        return

    cutoff = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime("%Y-%m-%d")
    order = {"low": 0, "medium": 1, "high": 2}
    log(f"STAGE 2 — parsing {len(raw)} headlines (cutoff {cutoff})")

    store = CsvStore(OUT, FIELDNAMES, key_field="company")
    log(f"  {len(store._keys)} company(ies) already on disk — skipped\n")

    stats = {"parsed": 0, "rejected": 0, "old": 0, "dup": 0, "lowconf": 0}
    seen: set[str] = set()
    try:
        for row in raw:
            rec = parse_headline(row)
            if not rec:
                stats["rejected"] += 1
                continue
            if not rec["funded_date"] and not args.no_fill_dates:
                rec["funded_date"] = fetch_published_date(rec["source_url"])
                polite_sleep(0.7)
            if rec["funded_date"] and rec["funded_date"] < cutoff:
                stats["old"] += 1
                continue
            if order[rec["confidence"]] < order[args.min_confidence]:
                stats["lowconf"] += 1
                continue
            key = norm_key(rec["company"])
            if key in seen or store.done(rec["company"]):
                stats["dup"] += 1
                continue
            seen.add(key)
            store.append(rec)          # flushed to disk right here
            stats["parsed"] += 1
            if args.limit and store.written >= args.limit:
                log(f"  limit reached ({args.limit})")
                break
    except KeyboardInterrupt:
        log("\n  interrupted — parsed rows are already saved")
    finally:
        store.close()

    log(f"\nDone -> {OUT.name}")
    log(f"  {stats['parsed']} companies written")
    log(f"  rejected (roundup / M&A / not-a-raise): {stats['rejected']}")
    log(f"  outside date window: {stats['old']}   duplicates: {stats['dup']}"
        f"   below min-confidence: {stats['lowconf']}")


if __name__ == "__main__":
    main()
