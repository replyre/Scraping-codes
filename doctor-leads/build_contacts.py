"""
Turn a google_<city>.csv (output of google_local_scraper*.py) into a clean,
sales-ready contacts CSV: normalized phone format, deduped by phone, dentist/
dermatologist rows sorted first.

Replaces the old build_lucknow_contacts.py / build_kanpur_contacts.py, which
also merged in OSM + Practo data. Those sources returned almost no phone
numbers (OSM ~1%, Practo 0% direct) and are no longer part of the pipeline —
Google local-pack search is the only source worth running.

Usage:
    python build_contacts.py --city Lucknow --google google_lucknow.csv --out lucknow_contacts.csv
    python build_contacts.py --city Kanpur --google google_kanpur.csv --out kanpur_contacts.csv
"""

from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path
from typing import Dict, List, Set

OUTPUT_FIELDS = [
    "name", "phone", "phone_clean", "specialty", "address",
    "rating", "reviews", "source", "notes",
]

PRIORITY_SPECIALTY_KEYWORDS = ("dent", "derma", "skin")


def is_priority_specialty(specialty: str) -> bool:
    s = specialty.lower()
    return any(kw in s for kw in PRIORITY_SPECIALTY_KEYWORDS)


def clean_phone(p: str) -> str:
    """Last 10 digits — used as dedupe key."""
    if not p:
        return ""
    digits = re.sub(r"[^0-9]", "", p)
    return digits[-10:] if len(digits) >= 10 else digits


def normalize_phone(p: str) -> str:
    """Display format: '+91 XXXXX XXXXX' for 10-digit mobiles, raw for landlines."""
    if not p:
        return ""
    digits = re.sub(r"[^0-9]", "", p)
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91 {digits[:5]} {digits[5:]}"
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        d = digits[2:]
        return f"+91 {d[:5]} {d[5:]}"
    return p.strip()


def load_google(path: Path) -> List[Dict[str, str]]:
    with path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    out: List[Dict[str, str]] = []
    for r in rows:
        phone = normalize_phone(r.get("phone", ""))
        out.append({
            "name": (r.get("name") or "").strip(),
            "phone": phone,
            "phone_clean": clean_phone(phone),
            "specialty": (r.get("category") or "").strip(),
            "address": (r.get("address") or "").strip(),
            "rating": (r.get("rating") or "").strip(),
            "reviews": (r.get("reviews") or "").strip(),
            "source": "google_local",
            "notes": (
                f"Hours: {r.get('hours_status','').strip()} | "
                f"Query: {r.get('query','').strip()}"
            ).strip(" |"),
        })
    return out


def build(google_csv: Path) -> List[Dict[str, str]]:
    rows = load_google(google_csv)

    seen_phones: Set[str] = set()
    final: List[Dict[str, str]] = []
    for r in rows:
        pc = r["phone_clean"]
        if pc:
            if pc in seen_phones:
                continue
            seen_phones.add(pc)
        final.append(r)

    # Sort: priority specialty (dentist/dermatologist) first, then alphabetical.
    final.sort(key=lambda r: (
        0 if is_priority_specialty(r["specialty"]) else 1,
        r["name"].lower(),
    ))
    return final


def main() -> None:
    p = argparse.ArgumentParser(description="Build a clean contacts CSV from a Google local-pack scrape")
    p.add_argument("--city", required=True)
    p.add_argument("--google", required=True, help="input google_<city>.csv")
    p.add_argument("--out", required=True, help="output contacts CSV")
    args = p.parse_args()

    google_path = Path(args.google)
    if not google_path.exists():
        raise SystemExit(f"missing: {google_path}")

    rows = build(google_path)
    out_path = Path(args.out)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=OUTPUT_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in OUTPUT_FIELDS})

    priority = sum(1 for r in rows if is_priority_specialty(r["specialty"]))
    print(f"TOTAL ROWS:           {len(rows)}")
    print(f"DENTIST/DERM:         {priority}")
    print(f"-> {out_path}")


if __name__ == "__main__":
    main()
