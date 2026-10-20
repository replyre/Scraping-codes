"""
Creator scoring + incremental CSV writer for the Rakhi card outreach push.

WHY THIS MODULE EXISTS
----------------------
Same reason as the leads scrapers: nothing is held in memory waiting for a
final write. `CreatorWriter` opens the CSV up front and flushes every creator
the moment it is parsed, so a captcha, a rate-limit or Ctrl+C never costs you
the run.

It also owns every judgement call, so discover.py and enrich.py can't disagree:
  * follower-count parsing ("1.2M Followers" -> 1200000)
  * contact extraction from a bio (email / phone / linktree)
  * the female-creator GUESS  -> a 0..1 confidence, never a hard label
  * rakhi-niche relevance     -> tags + a score
  * outreach_rank             -> HOT / WARM / COLD / REJECT

HONESTY RULE (carried over from the audit pipeline)
--------------------------------------------------
Anything we could not actually read is written as "unknown" — never inferred,
never left blank in a way that reads as "zero". `followers` is -1 when unread.
`female_confidence` is a probability with the reasons listed in
`female_signals`, so you can eyeball why a row scored the way it did.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime, timezone
from pathlib import Path

# ── SCHEMA ───────────────────────────────────────────────────────────────────
# One row per creator. Identical across discover.py and enrich.py so the files
# merge cleanly, exactly like the 23-column lead schema.
FIELDNAMES = [
    "outreach_rank",         # HOT / WARM / COLD / REJECT
    "handle",
    "display_name",
    "profile_url",
    "followers",             # int, or -1 when unknown
    "followers_display",     # "104K" / "unknown" — what we actually saw
    "follower_band",         # sub-50k / 50k-80k / 80k-150k (sweet spot) / ...
    "email",
    "phone",
    "link_in_bio",
    "female_confidence",     # 0.00 .. 1.00  (a GUESS, see female_signals)
    "female_signals",        # why it scored that way, pipe-separated
    "niche_score",
    "niche_tags",
    "is_verified",
    "category",
    "posts",
    "bio",
    "contact_source",        # serp_snippet / business_email / bio_regex / none
    "data_quality",          # enriched / serp_only / blocked
    "source",                # bing / google / manual
    "search_query",
    "date_scraped",
]

# Target band. Rahul's brief: 50k floor, "esp around 1 lac".
MIN_FOLLOWERS = 50_000
IDEAL_FOLLOWERS = 100_000
MAX_FOLLOWERS = 600_000          # above this, a ₹499-₹1999 product is a poor fit


# ── FOLLOWER PARSING ─────────────────────────────────────────────────────────

# Search engines write follower counts in several formats, and Google uses
# INDIAN notation on India-facing results:
#     "104K Followers, 812 Following"   (classic Instagram og:description)
#     "87K+ followers"                  (modern Google result block)
#     "1L+ followers"                   (1 lakh = 100,000)
#     "1.2Cr followers"                 (1 crore = 10,000,000)
# The '+' matters: "1L+" is a FLOOR, not an exact figure — see followers_from_text.
_FOLLOWER_RE = re.compile(
    r"([\d][\d,.]*)\s*(Cr|L|K|M|B)?\s*(\+?)\s*followers",
    re.IGNORECASE,
)

_MULTIPLIER = {
    "": 1,
    "K": 1_000,
    "L": 100_000,          # lakh
    "M": 1_000_000,
    "CR": 10_000_000,      # crore
    "B": 1_000_000_000,
}


def parse_count(raw: str, suffix: str = "") -> int:
    """
    ('1.2', 'M') -> 1200000 | ('50.3','K') -> 50300 | ('1','L') -> 100000
    Also accepts a fused string: '1.2M' -> 1200000. Junk -> -1.
    """
    if not raw:
        return -1
    s = raw.strip().replace(",", "").replace(" ", "")

    if not suffix:                       # fused form, e.g. '50.3K'
        m = re.fullmatch(r"([\d.]+)\s*(Cr|L|K|M|B)?", s, re.IGNORECASE)
        if not m:
            return -1
        s, suffix = m.group(1), (m.group(2) or "")

    mult = _MULTIPLIER.get(suffix.upper(), 1)
    try:
        return int(round(float(s) * mult))
    except ValueError:
        return -1


def followers_from_text(text: str) -> tuple[int, str]:
    """
    Pull the follower count out of a SERP block or og:description.
    Returns (count, what_we_literally_saw). (-1, 'unknown') when absent.

    `followers_display` deliberately preserves the raw string — so a "1L+" stays
    visibly approximate (it means "at least 100,000", not "exactly 100,000") and
    Stage 2 can replace it with the real number.
    """
    m = _FOLLOWER_RE.search(text or "")
    if not m:
        return -1, "unknown"
    number, suffix, plus = m.group(1), (m.group(2) or ""), m.group(3)
    seen = f"{number}{suffix}{plus}".strip()
    return parse_count(number, suffix), seen


def text_after_followers(text: str) -> str | None:
    """
    Everything following the '… followers' marker in a SERP block — which is
    where the bio sits. Returns None when there is no follower marker at all.
    """
    m = _FOLLOWER_RE.search(text or "")
    return text[m.end():] if m else None


def follower_band(n: int) -> str:
    if n < 0:
        return "unknown"
    if n < MIN_FOLLOWERS:
        return "sub-50k"
    if n < 80_000:
        return "50k-80k"
    if n <= 150_000:
        return "80k-150k (sweet spot)"
    if n <= 300_000:
        return "150k-300k"
    if n <= MAX_FOLLOWERS:
        return "300k-600k"
    return "600k+ (too big)"


# ── CONTACT EXTRACTION ───────────────────────────────────────────────────────

_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+\-]+\s?(?:@|\(at\)|\[at\]|\s+at\s+)\s?"
    r"[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
)
# Indian mobile, tolerant of the spacing creators use in bios.
_PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?([6-9]\d{4}[\s\-]?\d{5})\b")
_LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?"
    r"(linktr\.ee|beacons\.ai|bio\.link|linkin\.bio|taplink\.cc|komi\.io|"
    r"stan\.store|wa\.me|api\.whatsapp\.com)/\S+",
    re.IGNORECASE,
)


# Search snippets run text together, so an address is frequently followed
# straight away by the engine's own words: "…@gmail.com.Read more". A greedy TLD
# class swallows that ".Read". We therefore trim trailing dot-segments that do
# not look like a real TLD (lowercase, 2-6 letters).
_PLAUSIBLE_TLD = re.compile(r"^[a-z]{2,6}$")


def _trim_email_tail(addr: str) -> str:
    local, _, domain = addr.partition("@")
    segments = domain.split(".")
    while len(segments) > 2 and not _PLAUSIBLE_TLD.match(segments[-1]):
        segments.pop()
    # A two-segment domain whose TLD is still implausible is not an address.
    if len(segments) < 2 or not _PLAUSIBLE_TLD.match(segments[-1]):
        return ""
    return f"{local}@{'.'.join(segments)}"


def extract_email(text: str) -> str:
    """
    Creators obfuscate to dodge scrapers: 'name (at) gmail.com', 'name at gmail'.
    We normalise those back to a real address, because a human reading the bio
    would too. Returns '' when there is genuinely nothing there.
    """
    m = _EMAIL_RE.search(text or "")
    if not m:
        return ""
    raw = m.group(0)
    raw = re.sub(r"\s?(?:\(at\)|\[at\]|\s+at\s+)\s?", "@", raw, flags=re.IGNORECASE)
    raw = raw.replace(" ", "").strip(".,;:")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", raw):
        return ""
    return _trim_email_tail(raw)


# A WhatsApp link IS a phone number — 'wa.me/91XXXXXXXXXX'. Creators publish
# these far more often than a bare number, so check for them first.
_WA_RE = re.compile(
    r"(?:wa\.me|api\.whatsapp\.com/send\?phone=)/?(\+?\d{8,15})",
    re.IGNORECASE,
)
# Fallback: any plausible international number, so we don't silently drop a
# reachable creator just because they are not on an Indian mobile.
_INTL_RE = re.compile(r"\+(\d[\d\s\-]{7,16}\d)")


def extract_phone(text: str) -> str:
    """
    Returns a bare digit string, dialable as-is. Tries hardest-evidence first:
    a WhatsApp link, then an Indian mobile, then any international number.
    """
    text = text or ""

    if m := _WA_RE.search(text):
        return re.sub(r"\D", "", m.group(1))
    if m := _PHONE_RE.search(text):
        return re.sub(r"\D", "", m.group(1))
    if m := _INTL_RE.search(text):
        digits = re.sub(r"\D", "", m.group(1))
        # Guard against sweeping up a follower count or a date range.
        return digits if 8 <= len(digits) <= 15 else ""
    return ""


def extract_link(text: str) -> str:
    m = _LINK_RE.search(text or "")
    return m.group(0) if m else ""


# ── FEMALE-CREATOR GUESS ─────────────────────────────────────────────────────
# Rahul's product is a rakhi card a SISTER creates. The audience skews female,
# so female creators convert better — but gender is never stated on a profile.
# We therefore emit a CONFIDENCE plus the signals behind it, and let the human
# make the call on anything mid-range. Nothing here is asserted as fact.

_FEMALE_NAMES = {
    "aachal", "aaliya", "aanchal", "aarti", "aashna", "aditi", "adya", "akanksha",
    "akshara", "alia", "alisha", "amrita", "ananya", "anjali", "anju", "ankita",
    "anshika", "anu", "anupama", "anushka", "aparna", "apeksha", "archana",
    "arpita", "aruna", "asha", "ashwini", "avani", "ayesha", "bhakti", "bhavana",
    "bhavika", "bhumi", "bindu", "chahat", "chaitali", "chandni", "charu",
    "chhavi", "chitra", "damini", "darshana", "deepa", "deepali", "deepika",
    "devika", "dhara", "dhriti", "diksha", "dimple", "disha", "diya", "divya",
    "drishti", "ekta", "esha", "falguni", "gargi", "garima", "gauri", "geeta",
    "gitanjali", "gunjan", "harleen", "harshita", "heena", "hema", "hetal",
    "himani", "ira", "isha", "ishita", "jaanvi", "janhvi", "jasleen", "jaya",
    "jhanvi", "jinal", "juhi", "jyoti", "kajal", "kalpana", "kamini", "kanika",
    "karishma", "kashish", "kavita", "kavya", "keerthi", "khushi", "kiara",
    "kirti", "komal", "kranti", "kriti", "kritika", "krupa", "kshama", "lakshmi",
    "lalita", "latika", "lavanya", "leela", "madhu", "madhuri", "mahek", "maithili",
    "malvika", "mamta", "manasi", "manisha", "mansi", "maya", "meenakshi", "meera",
    "megha", "mehak", "mitali", "monica", "monika", "mrunal", "muskan", "naina",
    "namrata", "nandini", "natasha", "navya", "neelam", "neeta", "neha", "nidhi",
    "nikita", "nilam", "nisha", "nishtha", "nita", "niti", "nupur", "oorja",
    "paayal", "padma", "pallavi", "parul", "payal", "pooja", "poonam", "prachi",
    "pragya", "pranjal", "prerna", "preeti", "priya", "priyanka", "purvi",
    "radhika", "ragini", "rakhi", "ramya", "rashi", "rashmi", "reena", "rekha",
    "renu", "riddhi", "riya", "roshni", "ruchi", "rupal", "rushali", "saanvi",
    "sadhana", "sagarika", "sahiba", "sakshi", "samiksha", "sanaya", "sandhya",
    "sangeeta", "sanjana", "sanya", "sapna", "sarika", "sarita", "saumya",
    "savita", "sejal", "shalini", "shambhavi", "shanaya", "shefali", "shilpa",
    "shivani", "shraddha", "shreya", "shruti", "shubhangi", "shweta", "simran",
    "smita", "smriti", "sneha", "sonal", "sonali", "sonam", "sonia", "srishti",
    "stuti", "suchitra", "sudha", "sujata", "suman", "sumita", "sunita",
    "supriya", "surbhi", "shushmita", "sushmita", "swati", "tanisha", "tanvi",
    "tanya", "tara", "tejal", "trisha", "tulsi", "twinkle", "urvashi", "usha",
    "vaishali", "vaishnavi", "vandana", "vanshika", "varsha", "vidya", "vinita",
    "vishakha", "yamini", "yashika", "yukti", "zoya",
}

_MALE_NAMES = {
    "aakash", "aarav", "abhay", "abhishek", "aditya", "ajay", "akash", "akshay",
    "amit", "anand", "aniket", "anil", "ankit", "ankur", "anmol", "anup", "anurag",
    "arjun", "arun", "aryan", "ashish", "ashok", "atul", "ayush", "bharat",
    "chetan", "darshan", "deepak", "dev", "dhruv", "dinesh", "gaurav", "girish",
    "harsh", "harshad", "hemant", "hitesh", "jatin", "jay", "kapil", "karan",
    "kartik", "kunal", "lokesh", "mahesh", "manish", "manoj", "mayank", "mohit",
    "mukesh", "naman", "naveen", "nikhil", "nilesh", "nirav", "nitin", "pankaj",
    "paras", "parth", "pavan", "piyush", "prashant", "pratik", "praveen", "prem",
    "puneet", "rahul", "raj", "rajat", "rajesh", "rakesh", "ram", "raman",
    "ravi", "rishabh", "rohan", "rohit", "sachin", "sagar", "sahil", "sameer",
    "sandeep", "sanjay", "satish", "saurabh", "shashank", "shivam", "shubham",
    "siddharth", "sumit", "sunil", "suraj", "sushil", "tarun", "tushar", "uday",
    "umesh", "utkarsh", "varun", "vedant", "vibhor", "vikas", "vikram", "vinay",
    "vipul", "viral", "vishal", "vivek", "yash", "yogesh",
}

# Bio phrases a female creator writes about herself. Weighted by how rarely a
# male creator would write the same thing.
_FEMALE_BIO_SIGNALS = [
    (0.45, r"\bshe\s*/\s*her\b"),
    (0.40, r"\b(mom|mum|mommy|mumma|momma|mother)\s+of\b"),
    (0.35, r"\b(girl|woman|lady|ladies|female|behen|beti|didi|bahu|dulhan)\b"),
    (0.30, r"\b(wife|biwi|mrs\.?)\b"),
    (0.25, r"\b(saree|sari|lehenga|kurti|mehendi|bridal|bride|suhagan|nailart)\b"),
    (0.20, r"\b(makeup|skincare|beauty|mua)\b|\bhairstyl\w*"),
    (0.15, r"\b(homemaker|housewife|momlife|girlmom|sisters?)\b"),
    (0.12, r"(👩|👧|💃|👗|💅|🎀|💄|🌸|👰)"),
]

_MALE_BIO_SIGNALS = [
    (0.50, r"\bhe\s*/\s*him\b"),
    (0.35, r"\b(dad|papa|father)\s+of\b"),
    (0.30, r"\b(guy|man|men|male|bhai|husband|mr\.?)\b"),
    (0.20, r"\b(beard|gym\s?bro|fitness\s?coach)\b"),
]


def _first_token(name: str) -> str:
    """First alphabetic word of a display name, lowercased."""
    for tok in re.split(r"[^A-Za-z]+", name or ""):
        if len(tok) >= 2:
            return tok.lower()
    return ""


def guess_female(display_name: str, handle: str, bio: str) -> tuple[float, str]:
    """
    Returns (confidence 0..1, pipe-separated reasons).

    0.5 is deliberately "no idea" — not "probably not". Anything between 0.35
    and 0.65 should be eyeballed by a human before outreach.
    """
    score, signals = 0.5, []
    blob = f"{display_name} {bio}".lower()

    first = _first_token(display_name)
    if first in _FEMALE_NAMES:
        score += 0.35
        signals.append(f"female first name '{first}'")
    elif first in _MALE_NAMES:
        score -= 0.40
        signals.append(f"male first name '{first}'")

    # The handle is a weaker source than the display name (brand names, numbers),
    # so it only nudges.
    h = re.sub(r"[^a-z]", " ", (handle or "").lower())
    for tok in h.split():
        if tok in _FEMALE_NAMES and first not in _FEMALE_NAMES:
            score += 0.15
            signals.append(f"female name in handle '{tok}'")
            break
        if tok in _MALE_NAMES and first not in _MALE_NAMES:
            score -= 0.20
            signals.append(f"male name in handle '{tok}'")
            break

    for weight, pattern in _FEMALE_BIO_SIGNALS:
        if re.search(pattern, blob, re.IGNORECASE):
            score += weight
            signals.append(f"bio: {pattern}")
    for weight, pattern in _MALE_BIO_SIGNALS:
        if re.search(pattern, blob, re.IGNORECASE):
            score -= weight
            signals.append(f"bio(male): {pattern}")

    if not signals:
        signals.append("no gender signal found")

    return round(max(0.0, min(1.0, score)), 2), " | ".join(signals)


# ── RAKHI-NICHE RELEVANCE ────────────────────────────────────────────────────
# A 100k fitness creator is worth far less to this product than a 60k
# family/festive creator. Tags are additive; score is just how many fired.

# Trailing \b matters more than it looks: an early version used `\bmum` (which
# matches "MUMbai") and `\bart` (which matches "ARTist"), so a Mumbai makeup
# artist got tagged "mom,diy". Only genuine prefixes are left open-ended.
_NICHE_PATTERNS = [
    ("sibling",   r"\b(rakhi|raksha\s?bandhan|behen|bhai|siblings?|brother|sister)\b"),
    ("family",    r"\b(family|parivar|ghar)\b"),
    ("mom",       r"\b(mom|moms|mum|mums|mommy|mumma|momma|momlife|parenting|"
                  r"maa|mother|motherhood)\b"),
    ("festive",   r"\b(festive|festival|diwali|navratri|tyohar|celebration|"
                  r"puja|pooja)\b"),
    ("diy",       r"\b(diy|craft|crafts|handmade|hand\s?made|art|arts|"
                  r"calligraph\w*|origami|scrapbook\w*)\b"),
    ("gifting",   r"\b(gift|gifts|gifting|hamper|hampers|surprise)\b"
                  r"|personalis\w*|personaliz\w*"),
    ("lifestyle", r"\b(lifestyle|blogger|creator|influencer|vlog\w*)\b"),
    ("wedding",   r"\b(wedding|shaadi|bride|bridal|roka|haldi|mehendi)\b"),
    ("regional",  r"\b(hindi|desi|indian|india|bharat|marathi|gujarati|"
                  r"punjabi|bengali)\b"),
    ("emotional", r"\b(emotion\w*|feelings|memories|nostalg\w*)\b"
                  r"|heart\s?touch\w*|love\s?story"),
]


def niche_relevance(display_name: str, bio: str, category: str) -> tuple[int, str]:
    blob = f"{display_name} {bio} {category}".lower()
    tags = [tag for tag, pat in _NICHE_PATTERNS if re.search(pat, blob, re.IGNORECASE)]
    return len(tags), ",".join(tags)


# ── RANKING ──────────────────────────────────────────────────────────────────

def outreach_rank(followers: int, email: str, phone: str,
                  female_conf: float, niche_score: int) -> str:
    """
    The brief is: female creator, 50k+ followers (ideally ~1 lakh), contact in
    bio. So ranking turns on exactly those three things — SIZE, REACHABILITY and
    the FEMALE guess. `niche_score` is passed in but deliberately NOT used as a
    gate: it is recorded as tags for sorting later, never a filter.

    HOT    — reachable, near the ~1 lakh sweet spot, probably female.
    WARM   — reachable and in-band, but further from 1 lakh or gender unclear.
    COLD   — in-band but no direct contact (DM-only outreach), or likely male.
    REJECT — outside the follower band, or a count we could not verify at all.
    """
    reachable = bool(email or phone)

    if followers < 0:
        return "REJECT"                       # unverified size — never claim it
    if followers < MIN_FOLLOWERS or followers > MAX_FOLLOWERS:
        return "REJECT"

    if not reachable:
        return "COLD"
    if female_conf < 0.5:                     # probably not a female creator
        return "COLD"

    # Distance from the ~1 lakh sweet spot Rahul asked for.
    in_sweet_spot = 60_000 <= followers <= 200_000

    if in_sweet_spot and female_conf >= 0.65:
        return "HOT"
    return "WARM"


_RANK_ORDER = {"HOT": 0, "WARM": 1, "COLD": 2, "REJECT": 3}


def sort_key(row: dict) -> tuple:
    """HOT first; inside a rank, closest to 1 lac first."""
    f = int(row.get("followers") or -1)
    distance = abs(f - IDEAL_FOLLOWERS) if f > 0 else 10**9
    return (_RANK_ORDER.get(row.get("outreach_rank", "REJECT"), 9), distance)


# ── ROW BUILDER ──────────────────────────────────────────────────────────────

def build_row(*, handle: str, display_name: str = "", bio: str = "",
              followers: int = -1, followers_display: str = "unknown",
              posts: str = "unknown", category: str = "unknown",
              is_verified: str = "unknown", email: str = "", phone: str = "",
              link_in_bio: str = "", contact_source: str = "none",
              data_quality: str = "serp_only", source: str = "",
              search_query: str = "") -> dict:
    """
    Single place where a creator dict is assembled, so both stages produce
    identically-shaped rows. Contact fields are extracted from the bio here
    when the caller did not already supply a better value (e.g. Instagram's
    own business_email field, which beats any regex).
    """
    email = email or extract_email(bio)
    phone = phone or extract_phone(bio)
    link_in_bio = link_in_bio or extract_link(bio)
    if email and contact_source == "none":
        contact_source = "bio_regex"

    female_conf, female_signals = guess_female(display_name, handle, bio)
    n_score, n_tags = niche_relevance(display_name, bio, category)

    return {
        "outreach_rank": outreach_rank(followers, email, phone, female_conf, n_score),
        "handle": handle,
        "display_name": display_name or "unknown",
        "profile_url": f"https://www.instagram.com/{handle}/",
        "followers": followers,
        "followers_display": followers_display,
        "follower_band": follower_band(followers),
        "email": email,
        "phone": phone,
        "link_in_bio": link_in_bio,
        "female_confidence": f"{female_conf:.2f}",
        "female_signals": female_signals,
        "niche_score": n_score,
        "niche_tags": n_tags,
        "is_verified": is_verified,
        "category": category or "unknown",
        "posts": posts,
        # Keep the bio on one line so the CSV stays sane in Excel.
        "bio": re.sub(r"\s+", " ", bio or "").strip() or "unknown",
        "contact_source": contact_source,
        "data_quality": data_quality,
        "source": source,
        "search_query": search_query,
        "date_scraped": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
    }


# ── INCREMENTAL WRITER ───────────────────────────────────────────────────────

class CreatorWriter:
    """
    Append-and-flush CSV writer. Dedupes on handle across the whole run AND
    against whatever is already in the file, so re-runs are safe and resumable.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.seen: set[str] = set()
        self.count = 0

        if self.path.exists() and self.path.stat().st_size > 0:
            with self.path.open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    h = (row.get("handle") or "").strip().lower()
                    if h:
                        self.seen.add(h)
            self.count = len(self.seen)
            self._fh = self.path.open("a", encoding="utf-8-sig", newline="")
            self._writer = csv.DictWriter(self._fh, fieldnames=FIELDNAMES,
                                          extrasaction="ignore")
        else:
            self._fh = self.path.open("w", encoding="utf-8-sig", newline="")
            self._writer = csv.DictWriter(self._fh, fieldnames=FIELDNAMES,
                                          extrasaction="ignore")
            self._writer.writeheader()
            self._fh.flush()

    def has(self, handle: str) -> bool:
        return handle.strip().lower() in self.seen

    def write(self, row: dict) -> bool:
        """Returns False if this handle was already recorded."""
        h = (row.get("handle") or "").strip().lower()
        if not h or h in self.seen:
            return False
        self.seen.add(h)
        self._writer.writerow(row)
        self._fh.flush()          # on disk before we touch the network again
        self.count += 1
        return True

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass


def sort_csv_in_place(path: Path) -> int:
    """Re-sort a finished CSV: HOT first, then closest to 1 lac. Returns rows."""
    path = Path(path)
    if not path.exists():
        return 0
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    rows.sort(key=sort_key)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return len(rows)
