"""
Turn contacts_raw.csv into one outreach workbook.

Sheets:
  Contacts  - every contact in a single table. Filter the Status column:
                Contactable  published address, mail server checked - work from these
                Name only    office-holder named on the site/PDFs, no email published
                Excluded     dead mail domain or noise address, with the reason
  Coverage  - per college: what was found, and which key roles are still missing

What it does on the way:
  - strips designations the name pattern swallowed ("Dr. A. Kumar Dean Academics")
    and drops institution names it mistook for people
  - re-derives the role from the mailbox itself (hod.cse@, iqac@, dean.acad@) - the
    college's own label for whose desk it is beats prose that sat near the address
  - never asserts a name the address contradicts: on a personal mailbox the name is
    kept only if it matches the local-part, and re-paired if another known name does
  - flags names on shared desk mailboxes (director@) as "verify", because they were
    read off the page, not out of the address
  - when exactly one person is named for a role and the role's mailbox has no name,
    suggests the pairing in Notes - as a suggestion, never in the Name column

    py build_sheet.py
    py build_sheet.py --raw contacts_raw.csv --colleges colleges.csv --out contacts.xlsx
"""

import argparse
import csv
import os
import re

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HERE = os.path.dirname(os.path.abspath(__file__))

KEY_ROLES = ("IQAC", "Principal/Director", "Dean", "HOD")
STAFF_ROLES = KEY_ROLES + ("Registrar/Admin", "TPO/Placement")
FREE_MAIL = ("gmail.", "rediffmail.", "yahoo.", "hotmail.", "outlook.", "live.")

# The Dr./Prof. pattern also matches institution names ("Dr. <Name> Technical
# University") - those are not people.
NOT_A_PERSON = ("university", "college", "institute", "technical", "kalam", "academy",
                "society", "trust", "campus", "department", "council", "board")
ROLE_WORDS = re.compile(
    r"\b(hod|h\.?o\.?d|head|dean|director|principal|professor|prof|associate|assistant|"
    r"asst|asso|registrar|coordinator|incharge|in-charge|member|chairman|cadre|"
    r"department|dept|iqac|additional|addl|executive|managing|student|faculty|"
    r"designation|qualification|experience)\b", re.I)
TITLES = ("dr", "mr", "mrs", "ms", "prof", "shri", "smt", "col", "capt", "er", "sh")

# Local-parts that name a desk, not a person.
ROLE_LOCALPARTS = (
    "hod", "head", "dean", "director", "dir", "principal", "registrar", "coe", "iqac",
    "info", "admin", "office", "admission", "account", "contact", "enquiry", "mail",
    "placement", "tnp", "exam", "vc", "chancellor", "reception", "support", "helpdesk",
)
LOCALPART_ROLE = (
    ("iqac", "IQAC"), ("hod", "HOD"), ("head", "HOD"), ("dean", "Dean"),
    ("principal", "Principal/Director"), ("director", "Principal/Director"),
    ("dir", "Principal/Director"), ("vc", "Principal/Director"),
    ("registrar", "Registrar/Admin"), ("coe", "Registrar/Admin"),
    ("tnp", "TPO/Placement"), ("placement", "TPO/Placement"),
    ("admission", "Admissions/Generic"), ("info", "Admissions/Generic"),
)
MIN_PAIR_SCORE = 2

STATUS_ORDER = {"Contactable": 0, "Name only": 1, "Excluded": 2}
ROLE_ORDER = {"IQAC": 0, "Principal/Director": 1, "Dean": 2, "HOD": 3,
              "Registrar/Admin": 4, "TPO/Placement": 5, "Faculty": 6,
              "Admissions/Generic": 7, "": 8}
CONF_ORDER = {"HIGH": 0, "MED": 1, "LOW": 2}

HEAD_FILL = PatternFill("solid", fgColor="1F3864")
STATUS_FILL = {"Contactable": PatternFill("solid", fgColor="C6EFCE"),
               "Excluded": PatternFill("solid", fgColor="EDEDED")}


# ----------------------------------------------------------------------- names
def clean_name(name):
    name = name or ""
    if not name or any(b in name.lower() for b in NOT_A_PERSON):
        return ""
    if re.match(r"^(dr|prof)\.?\s*a\.?\s*p\.?\s*j\.?\b", name, re.I):
        return ""        # an affiliating university's namesake, boilerplate in PDFs
    m = ROLE_WORDS.search(name)
    if m and m.start() > 0:
        name = name[:m.start()]
    name = re.sub(r"\s+", " ", name).strip(" .,-")
    return name if len(name.replace(".", "").replace(" ", "")) >= 4 else ""


def name_key(name):
    parts = [re.sub(r"[^a-z]", "", p.lower()) for p in (name or "").split()]
    return "".join(p for p in parts if p and p not in TITLES)


def local_part(email):
    return re.sub(r"[^a-z]", "", email.split("@")[0].lower())


def looks_like_person_mailbox(email):
    """a.kumar@ encodes a person; hodcivil@ / director@ encode a desk."""
    lp = local_part(email)
    return bool(lp) and not any(lp.startswith(w) or w in lp for w in ROLE_LOCALPARTS)


def role_from_email(email, fallback):
    lp = local_part(email)
    if "iqac" in lp:                    # directoriqac@ is the IQAC desk, not the Director
        return "IQAC"
    for prefix, role in LOCALPART_ROLE:
        if lp.startswith(prefix):
            return role
    return fallback


def name_email_score(name, email):
    """3 = whole name in the local-part, 2 = surname + initial, 1 = surname only.

    Surname alone is too weak to address someone by - a department often has
    several people sharing one.
    """
    lp = local_part(email)
    parts = [re.sub(r"[^a-z]", "", p.lower()) for p in name.split()]
    parts = [p for p in parts if p and p not in TITLES]
    if not parts or not lp:
        return 0
    surname = parts[-1]
    if len(surname) <= 2 or surname not in lp:
        return 0
    if all(p in lp for p in parts):
        return 3
    return 2 if parts[0][:1] == lp[:1] else 1


def fix_pairings(rows):
    """Never print a name the address contradicts - per college."""
    by_college = {}
    for c in rows:
        by_college.setdefault(c["Abbr"], []).append(c)
    for group in by_college.values():
        known = {c["Name"] for c in group if c["Name"]}
        for c in group:
            if not (c["Email"] and c["Name"]) or not looks_like_person_mailbox(c["Email"]):
                continue
            scored = sorted(((name_email_score(n, c["Email"]), n) for n in known),
                            reverse=True)
            best_score, best_name = scored[0] if scored else (0, "")
            if best_score >= MIN_PAIR_SCORE:
                c["Name"] = best_name
            elif name_email_score(c["Name"], c["Email"]) < MIN_PAIR_SCORE:
                c["Name"] = ""


def suggest_pairings(contactable, names_only):
    """One named holder of a role + an unnamed mailbox for it = a likely pairing."""
    for c in contactable:
        if c["Name"] or c["Role"] not in KEY_ROLES or looks_like_person_mailbox(c["Email"]):
            continue
        named = {n["Name"] for n in contactable + names_only
                 if n["Abbr"] == c["Abbr"] and n["Role"] == c["Role"] and n["Name"]}
        if len(named) == 1:
            c["Notes"] = (f"Possibly {named.pop()} - named on another page for this "
                          f"role; verify before using")


# ----------------------------------------------------------------------- build
def read_colleges(path):
    if not os.path.exists(path):
        return {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        return {r["abbr"]: r for r in csv.DictReader(f) if r.get("abbr")}


def classify(r, base):
    """-> (status, reason)."""
    if not r["email"]:
        return ("Name only", "") if base["Name"] else (None, "")
    is_free = any(f in r["email"] for f in FREE_MAIL)
    if is_free and r["source_type"] == "pdf":
        return "Excluded", ("free webmail found inside a PDF - almost always a student, "
                            "applicant or affiliated society, not staff")
    if is_free and base["Role"] not in STAFF_ROLES:
        return "Excluded", ("free webmail with no institutional role attached - listed "
                            "on the site but not identifiable as staff")
    if r["mx"] == "no":
        return "Excluded", "domain has no mail server - would hard-bounce"
    return "Contactable", ""


def build(raw_path, colleges_path):
    with open(raw_path, newline="", encoding="utf-8-sig") as f:
        raw = list(csv.DictReader(f))
    colleges = read_colleges(colleges_path)

    rows, seen = [], set()
    for r in raw:
        name = clean_name(r["name_found"])
        base = {
            "College": (colleges.get(r["college"]) or {}).get("name") or r["college"],
            "Abbr": r["college"],
            "City": (colleges.get(r["college"]) or {}).get("city", ""),
            "Role": role_from_email(r["email"], r["role_bucket"]) if r["email"]
                    else r["role_bucket"],
            "Dept": r["dept"], "Name": name, "Email": r["email"],
            "Phone": r["phone_near"], "Verify name?": "", "Mailbox": r["mailbox_type"],
            "Confidence": r["confidence"], "MX": r["mx"], "Source": r["source_type"],
            "Source URL": r["source_url"], "Notes": "",
        }
        status, reason = classify(r, base)
        if not status:
            continue
        # the same person is often listed on several committee pages
        key = (base["Abbr"], base["Email"].lower()) if base["Email"] else \
              (base["Abbr"], name_key(name), base["Role"])
        if key in seen:
            continue
        seen.add(key)
        base["Status"] = status
        if reason:
            base["Notes"] = "Excluded: " + reason
        rows.append(base)

    contactable = [c for c in rows if c["Status"] == "Contactable"]
    names_only = [c for c in rows if c["Status"] == "Name only"]
    fix_pairings(contactable)
    for c in contactable:
        if c["Name"] and not looks_like_person_mailbox(c["Email"]):
            c["Verify name?"] = "CHECK - name taken from the page, not the address"
        elif c["Name"]:
            c["Verify name?"] = "ok - address matches the name"
    suggest_pairings(contactable, names_only)

    order = {a: i for i, a in enumerate(colleges)}
    rows.sort(key=lambda c: (STATUS_ORDER[c["Status"]], order.get(c["Abbr"], 999),
                             c["Abbr"], ROLE_ORDER.get(c["Role"], 8),
                             CONF_ORDER.get(c["Confidence"], 3),
                             c["Mailbox"] == "shared", c["Email"], c["Name"]))
    return rows, colleges


def write(rows, colleges, out_path):
    wb = openpyxl.Workbook()

    def header(ws, cols, widths):
        for j, (col, w) in enumerate(zip(cols, widths), start=1):
            cell = ws.cell(row=1, column=j, value=col)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = HEAD_FILL
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            ws.column_dimensions[get_column_letter(j)].width = w

    cols = ["Status", "College", "Abbr", "City", "Role", "Dept", "Name", "Email", "Phone",
            "Verify name?", "Mailbox", "Confidence", "MX", "Source", "Source URL", "Notes"]
    ws = wb.active
    ws.title = "Contacts"
    header(ws, cols, [13, 36, 10, 12, 18, 8, 26, 34, 15, 30, 20, 11, 7, 10, 55, 60])
    for i, c in enumerate(rows, start=2):
        for j, k in enumerate(cols, start=1):
            ws.cell(row=i, column=j, value=c[k] or None)
        if c["Status"] in STATUS_FILL:
            ws.cell(row=i, column=1).fill = STATUS_FILL[c["Status"]]
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions

    cov = wb.create_sheet("Coverage")
    ccols = ["Abbr", "College", "Contactable emails", *KEY_ROLES, "Names without email",
             "Still missing"]
    header(cov, ccols, [10, 38, 12, 7, 12, 7, 7, 12, 40])
    abbrs = list(colleges) + sorted({c["Abbr"] for c in rows} - set(colleges))
    for i, a in enumerate(abbrs, start=2):
        ok = [c for c in rows if c["Abbr"] == a and c["Status"] == "Contactable"]
        per = {r: sum(1 for c in ok if c["Role"] == r) for r in KEY_ROLES}
        vals = [a, (colleges.get(a) or {}).get("name", a), len(ok), *per.values(),
                sum(1 for c in rows if c["Abbr"] == a and c["Status"] == "Name only"),
                ", ".join(r for r, n in per.items() if not n) or "-"]
        for j, v in enumerate(vals, start=1):
            cov.cell(row=i, column=j, value=v)
    cov.freeze_panes = "A2"
    cov.auto_filter.ref = cov.dimensions

    wb.save(out_path)


def main():
    ap = argparse.ArgumentParser(description="Build the outreach workbook from contacts_raw.csv")
    ap.add_argument("--raw", default=os.path.join(HERE, "contacts_raw.csv"))
    ap.add_argument("--colleges", default=os.path.join(HERE, "colleges.csv"))
    ap.add_argument("--out", default=os.path.join(HERE, "college_contacts.xlsx"))
    args = ap.parse_args()
    if not os.path.exists(args.raw):
        raise SystemExit(f"{args.raw} not found - run harvest.py first.")

    rows, colleges = build(args.raw, args.colleges)
    write(rows, colleges, args.out)
    n = {s: sum(1 for c in rows if c["Status"] == s) for s in STATUS_ORDER}
    print(args.out)
    print(f"  Contactable : {n['Contactable']}")
    print(f"  Name only   : {n['Name only']}")
    print(f"  Excluded    : {n['Excluded']} (reason in Notes)")


if __name__ == "__main__":
    main()
