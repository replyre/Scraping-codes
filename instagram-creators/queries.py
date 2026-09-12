"""
Search queries for finding Indian FEMALE creators with contact details in bio.

WHAT WE ARE LOOKING FOR (and what we are NOT)
---------------------------------------------
Target: female creators, 50k+ followers, ideally ~1 lakh, with an email or phone
published in their Instagram bio.

We deliberately do NOT filter on rakhi / festive / sibling keywords. An earlier
version did, and it was wrong — it returned only rakhi-themed accounts and
buried the far larger pool of general female creators who are perfectly good
targets. Niche is recorded as a TAG on each creator (see niche_relevance) for
sorting later; it never restricts discovery.

THE TRICK THIS FILE EXPLOITS
----------------------------
A search result for an Instagram profile carries the follower count and the bio
right there in the snippet:

    Example Name (@example_handle) · Instagram · example_handle
    78.4K+ followers · creator@example.com · mom of two ...

So we never log into Instagram just to *discover* creators — we mine search
results. That is what makes this a ₹0 pipeline.

Each query pairs:
  * `site:instagram.com`  — profiles only (post/reel URLs get rejected later)
  * a CONTACT marker      — forces bios that actually publish an address
  * a FEMALE marker       — a phrase women write about themselves, or a common
                            female first name
Queries are tiered: tier 1 is the highest-yield set, tier 3 is the widest sweep.
"""

from __future__ import annotations

from itertools import product

# ── CONTACT MARKERS ──────────────────────────────────────────────────────────
# Best-first. A literal mail domain is the strongest evidence that the bio
# contains a real, reachable address.
CONTACT_MARKERS = [
    '"gmail.com"',
    '"@gmail.com"',
    '"for collabs"',
    '"business enquiries"',
    '"brand collabs"',
    '"for collaborations"',
    '"paid collabs"',
    '"outlook.com"',
    '"yahoo.com"',
    '"pr and collabs"',
]

# ── FEMALE MARKERS ───────────────────────────────────────────────────────────
# Phrases that overwhelmingly appear in women's bios. This is where the gender
# targeting actually happens — the downstream female_confidence score is only a
# guess, so biasing DISCOVERY does most of the real work.
# Every marker carries a geo term. Without one, '"gmail.com" "mom of"' returns
# mostly US/UK mom accounts — verified in a live run — which are useless here.
FEMALE_TIER1 = [
    '"she/her" india',
    '"mom of" india',
    '"lifestyle blogger" india',
    '"makeup artist" india',
    '"fashion blogger" india',
    '"beauty creator" india',
]

FEMALE_TIER2 = [
    '"mom blogger" india',
    '"skincare" "creator" india',
    '"saree" "blogger" india',
    '"bridal makeup artist" india',
    '"nail artist" india',
    '"hairstylist" india',
    '"homemaker" "creator" india',
    '"mother of two" india',
    '"fashion influencer" india',
    '"dietitian" india',
]

FEMALE_TIER3 = [
    '"content creator" "girl" india',
    '"digital creator" "her" india',
    '"food blogger" india "she"',
    '"fitness" "she/her" india',
    '"travel blogger" india "she"',
    '"dance" "creator" india "she"',
    '"student" "creator" india "she"',
    '"artist" india "she/her"',
]

# ── FEMALE FIRST NAMES ───────────────────────────────────────────────────────
# Searching the NAME itself is a strong, high-volume lever: an Instagram profile
# title is "<Real Name> (@handle)", so a name query matches the title directly.
# This is the highest-volume lever in the file: each name query reliably returns
# a fresh page of profiles, so widening this list scales the whole run.
NAME_SEEDS = [
    "priya", "neha", "pooja", "shruti", "sneha", "ananya", "riya", "aditi",
    "kavya", "megha", "nidhi", "divya", "shreya", "tanya", "simran", "khushi",
    "isha", "prachi", "sakshi", "muskan", "payal", "swati", "anjali", "kritika",
    "aarti", "akanksha", "ankita", "anushka", "aparna", "archana", "arpita",
    "bhavna", "chhavi", "deepika", "dimple", "disha", "diya", "ekta", "garima",
    "gauri", "gunjan", "harshita", "himani", "ishita", "jyoti", "kajal",
    "kanika", "karishma", "komal", "kriti", "lavanya", "mahek", "manasi",
    "mansi", "meera", "mehak", "mitali", "monika", "naina", "namrata",
    "nandini", "nikita", "nisha", "nupur", "pallavi", "parul", "poonam",
    "pragya", "preeti", "priyanka", "radhika", "rashmi", "renu", "riddhi",
    "roshni", "ruchi", "sanjana", "sapna", "sejal", "shalini", "shefali",
    "shilpa", "shivani", "shraddha", "shweta", "smriti", "sonal", "sonam",
    "srishti", "sudha", "suman", "supriya", "surbhi", "tanvi", "trisha",
    "twinkle", "urvashi", "vaishali", "vandana", "varsha", "vidya", "yamini",
]

# What a name query pairs with. Varying this multiplies the name sweep without
# repeating the same result page.
NAME_ROLES = [
    "creator india", "blogger", "influencer india", "content creator",
    "lifestyle india", "makeup artist",
]

# ── CITY BIAS ────────────────────────────────────────────────────────────────
# Adding a city both narrows and geolocates, surfacing mid-size creators that
# national queries bury under the big accounts.
CITIES = [
    "mumbai", "delhi", "jaipur", "lucknow", "indore",
    "ahmedabad", "pune", "kolkata", "chandigarh", "bhopal",
    "bengaluru", "hyderabad", "surat", "nagpur", "kanpur",
    "patna", "noida", "gurgaon", "vadodara", "rajkot",
    "coimbatore", "kochi", "dehradun", "raipur", "ranchi",
]

# Deliberately EMPTY. An earlier version pinned '"Followers" "on Instagram"'
# here to force profile pages — but stacking four exact-phrase constraints on
# top of `site:` collapsed Google's result count to near zero. Post/reel URLs
# are cheap to reject afterwards (handle_from_url does it), so keep queries
# loose and filter on our side instead.
PROFILE_HINT = ""


def _combine(contacts, markers) -> list[str]:
    return [
        " ".join(p for p in ("site:instagram.com", PROFILE_HINT, c, m) if p)
        for c, m in product(contacts, markers)
    ]


def build_queries(tier: int = 3) -> list[str]:
    """
    Returns de-duplicated queries, highest-yield first.

    tier=1 → strongest female markers × top contact markers
    tier=2 → adds more female markers + female first-name sweeps
    tier=3 → adds the widest female markers + city-biased sweeps
    """
    queries: list[str] = []

    queries += _combine(CONTACT_MARKERS[:4], FEMALE_TIER1)

    if tier >= 2:
        queries += _combine(CONTACT_MARKERS[:6], FEMALE_TIER2)
        queries += _combine(CONTACT_MARKERS[4:], FEMALE_TIER1)
        # Name sweeps: '"gmail.com" "priya" creator india'
        queries += [
            f'site:instagram.com "gmail.com" "{name}" {NAME_ROLES[0]}'
            for name in NAME_SEEDS
        ]

    if tier >= 3:
        queries += _combine(CONTACT_MARKERS[:4], FEMALE_TIER3)
        # Every remaining name × role pairing — the bulk of a tier-3 run.
        queries += [
            f'site:instagram.com "gmail.com" "{name}" {role}'
            for role, name in product(NAME_ROLES[1:], NAME_SEEDS)
        ]
        for city in CITIES:
            queries.append(
                f'site:instagram.com "gmail.com" "she/her" {city}')
            queries.append(
                f'site:instagram.com "gmail.com" "lifestyle blogger" {city}')
            queries.append(
                f'site:instagram.com "gmail.com" "makeup artist" {city}')
            queries.append(
                f'site:instagram.com "for collabs" "creator" {city}')

    seen, out = set(), []
    for q in queries:
        if q not in seen:
            seen.add(q)
            out.append(q)
    return out
