"""
College contact harvester
=========================
For each college in colleges.csv:
  1. resolve the OFFICIAL website (prefers .ac.in / .edu.in, rejects aggregators)
  2. crawl the pages where humans actually get named: IQAC, administration,
     leadership, departments/faculty, contact
  3. download + read the NAAC AQAR / SSR PDFs (the IQAC coordinator's email and
     mobile are a mandatory field in those, so this is the highest-yield step)
  4. pull every email with the nearest name + designation it sits next to
  5. bucket each contact into a role (IQAC, Principal/Director, Dean, HOD, Registrar,
     Placement, Faculty, Admissions), MX-check the domain, and write contacts_raw.csv

Nothing is guessed. Every row carries the exact URL it came from.

    py harvest.py                          # all colleges in colleges.csv
    py harvest.py ABC XYZ                  # only these (by abbr)
    py harvest.py --no-pdf                 # skip PDF parsing (much faster)
    py harvest.py --no-browser             # never fall back to headless Chromium
    py harvest.py --colleges my_list.csv --out my_contacts.csv
"""

import argparse
import concurrent.futures as cf
import csv
import os
import re
import time
import urllib.parse as up

import requests
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

try:
    import fitz  # PyMuPDF
    HAVE_PDF = True
except ImportError:
    HAVE_PDF = False

try:
    import dns.resolver
    HAVE_DNS = True
except ImportError:
    HAVE_DNS = False

HERE = os.path.dirname(os.path.abspath(__file__))
COLLEGES_CSV = os.path.join(HERE, "colleges.csv")
OUT_CSV = os.path.join(HERE, "contacts_raw.csv")
PDF_DIR = os.path.join(HERE, "pdfs")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"}

MAX_PAGES_PER_SITE = 45
MAX_PDFS_PER_SITE = 6
MAX_PDF_MB = 20
REQUEST_TIMEOUT = 25
POLITE_DELAY = 1.2          # seconds between requests to the same site

# Pages worth crawling, best first. Score = how likely a named contact lives there.
LINK_PRIORITY = [
    (100, ("iqac", "aqar", "ssr", "naac", "mandatory", "disclosure", "annual-report",
           "annualreport")),
    (90, ("dean", "hod", "head-of-department", "administration", "leadership",
          "governance", "management-team", "our-team", "director", "principal",
          "vice-chancellor", "registrar")),
    (80, ("faculty", "staff", "teaching", "directory", "department", "depart",
          "cse", "computer-science", "ece", "electronics", "mechanical", "civil")),
    (60, ("contact", "reach-us", "reach", "enquiry", "about-us", "about",
          "mandatory-disclosure", "disclosure", "nba", "committee", "document",
          "downloads")),
]

# Junk / non-institutional domains we never treat as the official site
AGGREGATORS = (
    "collegedunia", "shiksha", "careers360", "getmyuni", "collegedekho",
    "sarvgyan", "justdial", "facebook", "instagram", "twitter", "x.com",
    "linkedin", "youtube", "wikipedia", "indiamart", "quora", "collegesearch",
    "targetstudy", "icbse", "educationdunia", "successcds", "mapsofindia",
    "google", "bing", "duckduckgo", "amazon", "whatsapp", "collegebatch",
)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?\.[A-Za-z]{2,}")
NAME_RE = re.compile(
    r"\b(?:Dr|Prof|Professor|Mr|Mrs|Ms|Er|Shri|Smt|Capt|Col)\.?\s+"
    r"(?:[A-Z][A-Za-z.\-']{1,20}\s*){1,4}")

# Designation keywords -> role bucket (checked in order, first hit wins)
ROLE_RULES = [
    ("IQAC", ("iqac", "internal quality assurance", "quality assurance cell")),
    ("Principal/Director", ("principal", "director", "vice chancellor", "vice-chancellor",
                            "vice chancellor", "pro vice", "dean of the college")),
    ("Dean", ("dean",)),
    ("HOD", ("hod", "h.o.d", "head of department", "head of the department",
             "head - department", "head, department", "head of dept")),
    ("Registrar/Admin", ("registrar", "controller of examination", "coe",
                         "chief proctor", "administrative officer")),
    ("Faculty", ("professor", "assistant professor", "associate professor",
                 "asst. prof", "asso. prof", "lecturer", "faculty")),
    ("TPO/Placement", ("training and placement", "placement officer", "tpo")),
    ("Admissions/Generic", ("admission", "enquiry", "enquiries", "info", "contact",
                            "helpdesk", "office")),
]

# Local-parts that are obviously a shared mailbox, not a person
GENERIC_LOCALPARTS = (
    "info", "contact", "admission", "admissions", "enquiry", "enquiries", "office",
    "webmaster", "admin", "support", "help", "helpdesk", "mail", "hr", "career",
    "careers", "noreply", "no-reply", "donotreply", "sales", "accounts", "library",
)

DEPT_HINTS = {
    "CSE": ("computer science", "cse", "cs&e", "computer sci"),
    "IT": ("information technology", " it ", "it dept"),
    "ECE": ("electronics", "ece", "e&c", "electronics and communication"),
    "EE": ("electrical", "eee", " ee "),
    "ME": ("mechanical", " me "),
    "CE": ("civil", " ce "),
    "AI/DS": ("artificial intelligence", "data science", "aiml", "ai&ds"),
    "MBA": ("management studies", "mba", "business administration"),
    "MCA": ("mca", "computer application"),
    "Pharmacy": ("pharmac",),
}

_mx_cache = {}

# Plain requests gets a JS shell on a fair number of college sites (React/Next.js
# builds). Anything thinner than this gets re-fetched through a real browser.
THIN_HTML = 12000


class Renderer:
    """Lazy headless-Chromium fallback for JS-rendered pages. Reused across the run."""

    def __init__(self, enabled=True):
        self.enabled = enabled
        self._pw = None
        self._browser = None
        self.failed = False

    def _ensure(self):
        if self._browser or self.failed or not self.enabled:
            return
        try:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)
        except Exception as e:
            print(f"    ! browser fallback unavailable ({type(e).__name__}) - "
                  f"run 'playwright install chromium'")
            self.failed = True

    def render(self, url):
        self._ensure()
        if not self._browser:
            return None
        page = None
        try:
            page = self._browser.new_page(user_agent=UA, ignore_https_errors=True)
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2200)
            return page.content()
        except Exception:
            return None
        finally:
            if page:
                try:
                    page.close()
                except Exception:
                    pass

    def close(self):
        for obj in (self._browser, self._pw):
            try:
                obj.close() if obj is self._browser else obj.stop()
            except Exception:
                pass


RENDERER = Renderer()


_browser_only_hosts = set()     # hosts that refuse plain requests (some WAFs do)
_plain_failures = {}


def fetch_html(url, session, timeout=REQUEST_TIMEOUT):
    """Return (html, final_url). Falls back to a real browser for JS-only pages.

    Some sites refuse the requests client outright. Retrying plain HTTP on every page
    of such a site costs a full timeout each time, so after three straight failures the
    host is marked browser-only and we skip straight to Chromium.
    """
    host = up.urlparse(url).netloc.lower()
    html, final = "", url

    if host not in _browser_only_hosts:
        r = get(url, session, timeout=timeout)
        html = r.text if r and "html" in r.headers.get("Content-Type", "").lower() else ""
        final = r.url if r else url
        if not html:
            _plain_failures[host] = _plain_failures.get(host, 0) + 1
            if _plain_failures[host] >= 3:
                _browser_only_hosts.add(host)
        else:
            _plain_failures[host] = 0

    if len(html) < THIN_HTML:
        rendered = RENDERER.render(url)
        if rendered and len(rendered) > len(html):
            return rendered, final
    return html, final


# ----------------------------------------------------------------------------- net
def get(url, session, allow_pdf=False, timeout=REQUEST_TIMEOUT):
    """Fetch a URL. Retries once without TLS verification (many .ac.in certs are broken)."""
    for verify in (True, False):
        try:
            r = session.get(url, headers=HEADERS, timeout=timeout,
                            verify=verify, allow_redirects=True)
            ctype = r.headers.get("Content-Type", "").lower()
            if r.status_code >= 400:
                return None
            if not allow_pdf and "pdf" in ctype:
                return None
            return r
        except requests.exceptions.SSLError:
            continue
        except requests.RequestException:
            return None
    return None


STOPWORDS = ("institute", "institutes", "institution", "institutions", "college",
             "university", "management", "technology", "technologies", "engineering",
             "science", "sciences", "school", "memorial", "national", "northern",
             "india", "indian", "group", "campus", "and", "of", "the", "for",
             "rehabilitation", "studies", "department")
TLDS = (".ac.in", ".edu.in", ".org.in", ".co.in", ".edu", ".org", ".com", ".in", ".net")


def domain_candidates(abbr, name, city):
    """Plausible official domains, best guess first. No search engine involved."""
    words = [w for w in re.findall(r"[a-z]+", name.lower())]
    sig = [w for w in words if w not in STOPWORDS and len(w) > 2]
    acronym = "".join(w[0] for w in words if w not in ("and", "of", "the", "for"))
    stems = []

    def add(s):
        s = re.sub(r"[^a-z0-9]", "", (s or "").lower())
        if 3 <= len(s) <= 30 and s not in stems:
            stems.append(s)

    add(abbr)
    for t in abbr.lower().split():
        add(t)
    add(acronym)
    add(abbr.split()[0] + city.lower() if abbr else "")   # e.g. abc + city -> abccity
    if sig:
        add(sig[0])
        add("".join(sig[:2]))
        add(sig[0] + city.lower())
        add(sig[0] + "institute")
        add(sig[0] + "group")
        add(acronym + city.lower())
    add("".join(w[0] for w in sig))

    # TLD-major ordering: every stem's .ac.in is tried before any stem's .com,
    # because Indian colleges live on .ac.in / .edu.in almost without exception.
    out = []
    for tld in TLDS:
        for stem in stems:
            out.append(stem + tld)
    return out


def site_matches_college(html, abbr, name, city=""):
    """Guard against parked pages and same-acronym strangers.

    A college homepage prints its own name and its city. Requiring the city is what
    stops a short acronym from resolving to an unrelated organisation abroad that
    happens to own the same letters.
    """
    text = re.sub(r"\s+", " ", BeautifulSoup(html, "lxml").get_text(" ", strip=True).lower())
    if len(text) < 400:
        return False
    flat = re.sub(r"[^a-z0-9]", "", text)

    if city and city.lower() not in text:
        return False
    words = {w for w in re.findall(r"[a-z]+", name.lower()) if len(w) > 2
             and w not in ("and", "the", "for")}
    frac = sum(1 for w in words if w in text) / max(1, len(words))
    abbr_hit = re.sub(r"[^a-z0-9]", "", abbr.lower()) in flat
    return frac >= 0.5 or abbr_hit


def resolve_by_dns(abbr, name, city, session):
    """DNS-probe candidate domains, then confirm the homepage is really this college."""
    if not HAVE_DNS:
        return ""
    cands = domain_candidates(abbr, name, city)

    def alive(host):
        try:
            dns.resolver.resolve(host, "A", lifetime=4)
            return host
        except Exception:
            return None

    with cf.ThreadPoolExecutor(max_workers=16) as pool:
        live = [h for h in pool.map(alive, cands) if h]
    live = live[:14]  # candidates are already ordered best-guess first

    for cand in live:
        for scheme in ("https://", "http://"):
            html, final = fetch_html(scheme + cand, session, timeout=12)
            if html and site_matches_college(html, abbr, name, city):
                return f"{up.urlparse(final).scheme}://{up.urlparse(final).netloc}"
            if html:
                break
    return ""


SEARCH_ENDPOINTS = [
    "https://search.brave.com/search?q={q}",          # works reliably from here
    "https://html.duckduckgo.com/html/?q={q}",        # fallback
    "https://www.bing.com/search?q={q}",              # fallback
]


def resolve_website(name, city, session, abbr=""):
    """Find the official site via web search, preferring academic TLDs.

    The abbreviation is the strongest signal available - colleges run by the same
    group share most of their name, so the abbreviation is what keeps one college
    from resolving to its sister institution's domain.
    """
    query = f"{abbr} {name} {city} official website".strip()
    hrefs = []
    for tmpl in SEARCH_ENDPOINTS:
        r = get(tmpl.format(q=up.quote(query)), session)
        time.sleep(POLITE_DELAY)
        if not r or len(r.text) < 3000:
            continue
        soup = BeautifulSoup(r.text, "lxml")
        hrefs = [a.get("href") or "" for a in soup.find_all("a", href=True)]
        if any(".ac.in" in h or ".edu.in" in h for h in hrefs):
            break
    candidates = []
    for href in hrefs:
        # DDG wraps results in /l/?uddg=<encoded>
        if "uddg=" in href:
            href = up.unquote(href.split("uddg=")[1].split("&")[0])
        if not href.startswith("http"):
            continue
        host = up.urlparse(href).netloc.lower()
        if not host or any(bad in host for bad in AGGREGATORS):
            continue
        score = 0
        if host.endswith(".ac.in"):
            score += 50
        elif host.endswith(".edu.in") or host.endswith(".edu"):
            score += 40
        elif host.endswith(".org") or host.endswith(".in"):
            score += 15
        # the abbreviation appearing in the host is near-decisive
        stem = host.replace("www.", "").split(".")[0]
        for variant in {re.sub(r"[^a-z0-9]", "", abbr.lower())} | \
                       {re.sub(r"[^a-z0-9]", "", t) for t in abbr.lower().split()}:
            if len(variant) >= 3:
                if stem == variant:
                    score += 120
                elif stem.startswith(variant):
                    score += 80
                elif variant in stem:
                    score += 40
        # reward name-token overlap with the host
        tokens = [t for t in re.findall(r"[a-z]{4,}", name.lower())
                  if t not in ("institute", "college", "university", "management",
                               "technology", "engineering", "science", "sciences",
                               "school", "memorial", "national", "northern", "india")]
        score += sum(6 for t in tokens if t[:6] in host)
        candidates.append((score, f"{up.urlparse(href).scheme}://{host}"))
    if not candidates:
        return ""
    # dedupe by host, best score wins, then confirm the homepage actually loads
    best = {}
    for score, url in candidates:
        h = up.urlparse(url).netloc
        if h not in best or score > best[h][0]:
            best[h] = (score, url)
    ranked = sorted(best.values(), reverse=True)
    for _, url in ranked[:4]:
        r = get(url, session)
        time.sleep(POLITE_DELAY)
        if r and len(r.text) > 800:
            return r.url.rstrip("/") if r.url.count("/") <= 3 else url
    return ranked[0][1] if ranked else ""


def mx_ok(domain):
    """Does this domain actually accept mail? Cheap bounce-risk filter."""
    if not HAVE_DNS:
        return ""
    d = domain.lower()
    if d in _mx_cache:
        return _mx_cache[d]
    result = "no"
    try:
        answers = dns.resolver.resolve(d, "MX", lifetime=6)
        result = "yes" if len(answers) else "no"
    except Exception:
        try:
            dns.resolver.resolve(d, "A", lifetime=6)
            result = "a-only"
        except Exception:
            result = "no"
    _mx_cache[d] = result
    return result


# ------------------------------------------------------------------- extraction
def deobfuscate(text):
    t = text
    t = re.sub(r"\s*[\[\(\{]\s*(?:at|AT)\s*[\]\)\}]\s*", "@", t)
    t = re.sub(r"\s*[\[\(\{]\s*(?:dot|DOT)\s*[\]\)\}]\s*", ".", t)
    t = re.sub(r"\s+_?at_?\s+", "@", t)
    t = re.sub(r"\s+_?dot_?\s+", ".", t)
    t = t.replace("&#64;", "@").replace("&commat;", "@")
    return t


def classify_role(*texts):
    blob = " ".join(t for t in texts if t).lower()
    blob = " " + re.sub(r"\s+", " ", blob) + " "
    for bucket, keys in ROLE_RULES:
        if any(k in blob for k in keys):
            return bucket
    return ""


def guess_dept(*texts):
    blob = " " + re.sub(r"\s+", " ", " ".join(t for t in texts if t).lower()) + " "
    for dept, keys in DEPT_HINTS.items():
        if any(k in blob for k in keys):
            return dept
    return ""


def context_for_email(soup_node):
    """Walk up from the email's element to the nearest row/list-item/card."""
    node = soup_node
    for _ in range(6):
        if node is None:
            break
        if getattr(node, "name", None) in ("tr", "li", "td", "div", "p", "section", "article"):
            text = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
            if 15 <= len(text) <= 600:
                return text
        node = getattr(node, "parent", None)
    return ""


def emails_from_html(html, page_url, college):
    """Yield contact dicts from one HTML page."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    title = re.sub(r"\s+", " ", (soup.title.get_text(strip=True) if soup.title else ""))
    found = {}

    # 1) mailto: links carry the cleanest signal
    for a in soup.select('a[href^="mailto:"]'):
        addr = up.unquote(a["href"][7:].split("?")[0]).strip()
        for m in EMAIL_RE.finditer(deobfuscate(addr)):
            found.setdefault(m.group(0).lower(), context_for_email(a))

    # 2) obfuscated / plain-text addresses in the body
    raw = deobfuscate(soup.get_text(" ", strip=True))
    for m in EMAIL_RE.finditer(raw):
        addr = m.group(0).lower()
        if addr in found:
            continue
        window = raw[max(0, m.start() - 220): m.end() + 120]
        found[addr] = re.sub(r"\s+", " ", window)

    for addr, ctx in found.items():
        yield build_row(college, addr, ctx, title, page_url, "website")

    # A name with no published email is still worth having - you can ask for that
    # person by name at the front desk, or find them on LinkedIn.
    yield from people_from_html(soup, title, page_url, college, set(found))


PERSON_ROLE_RE = re.compile(
    r"(iqac|internal quality assurance|head of (?:the )?department|head of dept|"
    r"\bhod\b|h\.o\.d|\bdean\b|principal|\bdirector\b|vice[- ]chancellor|registrar|"
    r"coordinator)", re.I)


def people_from_html(soup, title, page_url, college, known_emails):
    """Named office-holders on faculty / administration pages, email or not."""
    seen = set()
    for node in soup.find_all(["tr", "li", "div", "p", "td", "h3", "h4", "h5"]):
        text = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
        if not (20 <= len(text) <= 320):
            continue
        if not PERSON_ROLE_RE.search(text):
            continue
        names = NAME_RE.findall(text)
        if not names:
            continue
        name = re.sub(r"\s+", " ", names[0]).strip(" .,")
        role = classify_role(text, title)
        if role not in ("IQAC", "Principal/Director", "Dean", "HOD"):
            continue
        key = (name.lower(), role)
        if key in seen:
            continue
        seen.add(key)
        row = build_row(college, "", text, title, page_url, "website-name-only")
        row["name_found"] = name
        row["role_bucket"] = role
        row["mailbox_type"] = "name only - no email published"
        row["confidence"] = "MED" if role in ("IQAC", "Principal/Director") else "LOW"
        yield row


def emails_from_pdf(pdf_bytes, pdf_url, college):
    """AQAR / SSR PDFs: the IQAC coordinator block lives here."""
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        return
    found = {}
    for page in doc:
        try:
            text = deobfuscate(page.get_text("text"))
        except Exception:
            continue
        for m in EMAIL_RE.finditer(text):
            addr = m.group(0).lower()
            if addr in found:
                continue
            window = text[max(0, m.start() - 300): m.end() + 150]
            found[addr] = re.sub(r"\s+", " ", window)
    doc.close()
    label = os.path.basename(up.urlparse(pdf_url).path) or "pdf"
    for addr, ctx in found.items():
        yield build_row(college, addr, ctx, label, pdf_url, "pdf")


# Institution names get matched by the Dr./Prof. pattern too ("Dr. A.P.J. Abdul Kalam
# Technical University") - those are not people.
NOT_A_PERSON = ("university", "college", "institute", "technical", "kalam", "academy",
                "society", "trust", "campus", "department", "council", "board")


def build_row(college, addr, context, page_title, source_url, source_type):
    addr = addr.strip(".,;:'\"()[]<>").lower()
    localpart, _, domain = addr.partition("@")
    name = ""
    for cand in NAME_RE.findall(context or ""):
        cand = re.sub(r"\s+", " ", cand).strip(" .,")
        if not any(bad in cand.lower() for bad in NOT_A_PERSON):
            name = cand
            break
    role = classify_role(context, localpart, page_title)

    # local-part shape often beats prose: hod.cse@, dean.acad@, iqac@
    lp = localpart.replace("_", ".").replace("-", ".")
    if not role or role in ("Faculty", "Admissions/Generic"):
        lp_role = classify_role(" " + lp.replace(".", " ") + " ")
        if lp_role and lp_role != "Admissions/Generic":
            role = lp_role

    is_generic = localpart in GENERIC_LOCALPARTS or lp.split(".")[0] in GENERIC_LOCALPARTS
    phones = re.findall(r"(?:\+91[\s\-]?)?\b[6-9]\d{9}\b", context or "")

    # confidence: named person + a role we care about + institutional domain
    conf = 0
    if name:
        conf += 2
    if role in ("IQAC", "Principal/Director", "Dean", "HOD"):
        conf += 2
    if domain.endswith((".ac.in", ".edu.in", ".edu")):
        conf += 1
    if source_type == "pdf" and role == "IQAC":
        conf += 1
    if is_generic and not name:
        conf -= 1
    confidence = "HIGH" if conf >= 4 else "MED" if conf >= 2 else "LOW"

    return {
        "college": college,
        "email": addr,
        "name_found": name,
        "role_bucket": role,
        "dept": guess_dept(context, lp.replace(".", " ")),
        "mailbox_type": "shared" if is_generic else "personal/role",
        "phone_near": phones[0] if phones else "",
        "confidence": confidence,
        "mx": "",
        "source_type": source_type,
        "source_url": source_url,
        "page_title": page_title[:120],
        "context": (context or "")[:400],
    }


# ----------------------------------------------------------------------- crawler
def link_score(href, anchor_text):
    blob = (href + " " + anchor_text).lower()
    for score, keys in LINK_PRIORITY:
        if any(k in blob for k in keys):
            return score
    return 0


def host_allowed(host, base_host):
    """Same site, or a close alias of it.

    Colleges routinely run two domains - the site on abcitm.ac.in, the mail and
    faculty pages on an older abcnitm.ac.in. Matching on the first and last three
    characters of the stem catches that without opening the crawl to the whole web.
    """
    host = host.lower().replace("www.", "")
    if host == base_host or host.endswith("." + base_host) or base_host.endswith("." + host):
        return True
    a = re.sub(r"[^a-z0-9]", "", host.split(".")[0])
    b = re.sub(r"[^a-z0-9]", "", base_host.split(".")[0])
    if len(a) < 5 or len(b) < 5:
        return False
    same_suffix = host.split(".", 1)[-1] == base_host.split(".", 1)[-1]
    return same_suffix and a[:3] == b[:3] and a[-3:] == b[-3:]


def crawl_site(base, college, session, do_pdf=True):
    """Priority-first crawl of the site + its accreditation PDFs."""
    rows, seen_pages, seen_pdfs = [], set(), []
    base_host = up.urlparse(base).netloc.lower().replace("www.", "")
    queue = [(1000, base)]
    pdf_queue = []
    # Seed the paths that carry contacts even when nothing links to them prominently.
    for path in ("/mandatory-disclosure/", "/iqac/", "/important-documents/",
                 "/contact/", "/contact-us/", "/administration/", "/downloads/"):
        queue.append((95, base.rstrip("/") + path))

    while queue and len(seen_pages) < MAX_PAGES_PER_SITE:
        queue.sort(reverse=True)
        _, url = queue.pop(0)
        norm = url.split("#")[0].rstrip("/")
        if norm in seen_pages:
            continue
        seen_pages.add(norm)

        html, final_url = fetch_html(url, session)
        time.sleep(POLITE_DELAY)
        if not html:
            continue
        rows.extend(emails_from_html(html, final_url, college))

        soup = BeautifulSoup(html, "lxml")
        for a in soup.find_all("a", href=True):
            href = up.urljoin(final_url, a["href"].strip())
            if not href.startswith(("http://", "https://")):
                continue
            if not host_allowed(up.urlparse(href).netloc, base_host):
                continue
            text = a.get_text(" ", strip=True)[:120]
            if href.lower().split("?")[0].endswith(".pdf"):
                # AQAR/SSR name the IQAC coordinator; AICTE mandatory-disclosure PDFs
                # name the Principal with a direct email and phone.
                if do_pdf and HAVE_PDF and link_score(href, text) >= 60:
                    if href not in [p for p, _ in pdf_queue]:
                        pdf_queue.append((href, text))
                continue
            if any(href.lower().endswith(ext) for ext in
                   (".jpg", ".jpeg", ".png", ".gif", ".zip", ".doc", ".docx",
                    ".xls", ".xlsx", ".ppt", ".pptx", ".mp4", ".webp", ".svg")):
                continue
            s = link_score(href, text)
            if s > 0 and href.split("#")[0].rstrip("/") not in seen_pages:
                queue.append((s, href))

    # accreditation PDFs — newest-looking first (2024/2025/2026 in the filename)
    def pdf_rank(item):
        u = item[0].lower()
        year = max([int(y) for y in re.findall(r"20\d\d", u)] or [0])
        return (year, "aqar" in u or "ssr" in u)
    pdf_queue.sort(key=pdf_rank, reverse=True)

    os.makedirs(PDF_DIR, exist_ok=True)
    for pdf_url, _ in pdf_queue[:MAX_PDFS_PER_SITE]:
        r = get(pdf_url, session, allow_pdf=True)
        time.sleep(POLITE_DELAY)
        if not r or not r.content[:5].startswith(b"%PDF"):
            continue
        if len(r.content) > MAX_PDF_MB * 1024 * 1024:
            continue
        seen_pdfs.append(pdf_url)
        rows.extend(emails_from_pdf(r.content, pdf_url, college))
        fname = re.sub(r"[^A-Za-z0-9._\-]", "_", f"{college}_{os.path.basename(up.urlparse(pdf_url).path)}")
        try:
            with open(os.path.join(PDF_DIR, fname[:120]), "wb") as f:
                f.write(r.content)
        except OSError:
            pass

    return rows, len(seen_pages), len(seen_pdfs)


FIELDS = ["college", "email", "name_found", "role_bucket", "dept", "mailbox_type",
          "phone_near", "confidence", "mx", "source_type", "source_url",
          "page_title", "context"]


def save_resolved_sites(resolved):
    """Write discovered domains back into colleges.csv without touching other rows."""
    found = {r["abbr"]: r["website"] for r in resolved if r.get("website")}
    if not found:
        return
    with open(COLLEGES_CSV, newline="", encoding="utf-8-sig") as f:
        every = [r for r in csv.DictReader(f) if r.get("name")]
    for r in every:
        if not (r.get("website") or "").strip() and found.get(r["abbr"]):
            r["website"] = found[r["abbr"]]
    try:
        with open(COLLEGES_CSV, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["abbr", "name", "city", "website"])
            w.writeheader()
            w.writerows({k: r.get(k, "") for k in ("abbr", "name", "city", "website")}
                        for r in every)
    except OSError:
        pass    # open in Excel - not worth losing the crawl over


def main():
    global COLLEGES_CSV, OUT_CSV, PDF_DIR
    ap = argparse.ArgumentParser(description="Harvest sourced contacts from college websites.")
    ap.add_argument("abbrs", nargs="*", help="only crawl these colleges (abbr column)")
    ap.add_argument("--colleges", default=COLLEGES_CSV, help="input CSV: abbr,name,city,website")
    ap.add_argument("--out", default=OUT_CSV, help="output CSV (default contacts_raw.csv)")
    ap.add_argument("--pdf-dir", default=PDF_DIR, help="where downloaded PDFs are kept")
    ap.add_argument("--no-pdf", action="store_true", help="skip AQAR/SSR/disclosure PDFs")
    ap.add_argument("--no-browser", action="store_true", help="never use headless Chromium")
    args = ap.parse_args()
    COLLEGES_CSV, OUT_CSV, PDF_DIR = args.colleges, args.out, args.pdf_dir
    do_pdf = not args.no_pdf
    RENDERER.enabled = not args.no_browser
    only = {a.upper() for a in args.abbrs}

    with open(COLLEGES_CSV, newline="", encoding="utf-8-sig") as f:
        colleges = [r for r in csv.DictReader(f) if r.get("name")]
    if only:
        colleges = [c for c in colleges if c["abbr"].upper() in only]
    if not colleges:
        print("No colleges matched.")
        return

    if not HAVE_PDF and do_pdf:
        print("! PyMuPDF missing - PDF parsing disabled (pip install pymupdf)")

    session = requests.Session()

    # Keep what earlier runs already found for colleges we are not crawling now, so
    # `py harvest.py NEWCOLLEGE` tops the file up instead of replacing it.
    all_rows = []
    if os.path.exists(OUT_CSV):
        crawling_now = {c["abbr"] for c in colleges}
        with open(OUT_CSV, newline="", encoding="utf-8-sig") as f:
            all_rows = [r for r in csv.DictReader(f) if r.get("college") not in crawling_now]
        if all_rows:
            print(f"Keeping {len(all_rows)} existing rows from colleges not in this run.")
    resolved = []

    for i, c in enumerate(colleges, 1):
        abbr, name = c["abbr"], c["name"]
        site = (c.get("website") or "").strip()
        print(f"\n[{i}/{len(colleges)}] {abbr} - {name}")
        if not site:
            site = resolve_by_dns(abbr, name, c.get("city", ""), session)
            how = "dns"
            if not site:
                site = resolve_website(name, c.get("city", ""), session, abbr=abbr)
                how = "search"
            print(f"    site: {site + ' (' + how + ')' if site else 'NOT FOUND - fill the website column in colleges.csv manually'}")
        else:
            print(f"    site: {site} (from colleges.csv)")
        resolved.append({**c, "website": site})
        save_resolved_sites(resolved)   # persist immediately - discovery is the slow part
        if not site:
            continue

        try:
            rows, npages, npdfs = crawl_site(site, abbr, session, do_pdf=do_pdf)
        except KeyboardInterrupt:
            print("    interrupted - saving what we have")
            break
        except Exception as e:
            print(f"    ! crawl failed: {type(e).__name__}: {e}")
            continue

        # dedupe per college, keeping the most informative row per address
        best = {}
        rank = {"HIGH": 3, "MED": 2, "LOW": 1}
        for r in rows:
            # name-only rows dedupe on person+role, emailed rows on the address
            k = r["email"] or f"{r['name_found'].lower()}|{r['role_bucket']}"
            if k not in best or (rank[r["confidence"]], len(r["name_found"])) > \
                                (rank[best[k]["confidence"]], len(best[k]["name_found"])):
                best[k] = r
        rows = list(best.values())
        for r in rows:
            r["mx"] = mx_ok(r["email"].split("@")[1]) if "@" in r["email"] else ""

        emails = sum(1 for r in rows if r["email"])
        keyroles = sum(1 for r in rows if r["email"] and r["role_bucket"] in
                       ("IQAC", "Principal/Director", "Dean", "HOD"))
        nameonly = sum(1 for r in rows if not r["email"])
        print(f"    {npages} pages, {npdfs} PDFs -> {emails} emails "
              f"({keyroles} key-role) + {nameonly} named office-holders without an email")
        all_rows.extend(rows)

        # write after every college so a crash never loses work
        order = {"IQAC": 0, "Principal/Director": 1, "Dean": 2, "HOD": 3,
                 "Registrar/Admin": 4, "Faculty": 5, "TPO/Placement": 6,
                 "Admissions/Generic": 7, "": 8}
        rank2 = {"HIGH": 0, "MED": 1, "LOW": 2}
        all_rows.sort(key=lambda r: (r["college"], order.get(r["role_bucket"], 8),
                                     rank2[r["confidence"]], r["email"]))
        with open(OUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(all_rows)

    RENDERER.close()
    print(f"\nDone. {len(all_rows)} contacts -> {OUT_CSV}")
    print("Next: py build_sheet.py   (filters, verifies names, writes the outreach workbook)")


if __name__ == "__main__":
    main()
