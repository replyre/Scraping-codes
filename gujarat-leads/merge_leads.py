"""
Merge Google Maps + JustDial + Google Search leads into one final CSV.

Dedup rule (fixed):
  - Primary key is the NORMALISED PHONE. Two rows with the same phone are the
    same business -> keep the first (best-ranked) one.
  - Business name is only used as a fallback duplicate check for rows that have
    NO phone. Previously any two rows sharing a name were collapsed even when
    their phones differed, which silently dropped genuinely distinct leads
    (e.g. two different "Sharma Interiors" in different cities).

Sorts by lead_rank so the best leads (Instagram-only/no-website, brand new) are
at the top.

Usage:
    py -3 merge_leads.py
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

from lead_writer import FIELDNAMES

SOURCE_CSVS = [
    Path("gujarat_leads.csv"),
    Path("justdial_leads.csv"),
    Path("google_search_leads.csv"),
]
FINAL_CSV = Path("ALL_LEADS_FINAL.csv")


def normalise_phone(p: str) -> str:
    digits = re.sub(r"\D", "", p or "")
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    return digits[-10:] if len(digits) >= 10 else ""


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def merge() -> None:
    all_rows: list[dict] = []
    for path in SOURCE_CSVS:
        rows = read_csv(path)
        print(f"{path.name}: {len(rows)}")
        all_rows += rows
    print(f"Total before dedup: {len(all_rows)}")

    # Sort first so that when we dedup, the row we KEEP is the best-ranked one.
    def rank_of(r: dict) -> int:
        try:
            return int(r.get("lead_rank") or 999999)
        except (TypeError, ValueError):
            return 999999
    all_rows.sort(key=rank_of)

    seen_phones: set[str] = set()
    seen_nameless: set[str] = set()   # name-dedup ONLY for rows with no phone
    deduped: list[dict] = []

    for row in all_rows:
        phone = normalise_phone(row.get("phone", ""))
        name  = (row.get("business_name", "") or "").lower().strip()

        if phone:
            if phone in seen_phones:
                continue
            seen_phones.add(phone)
        else:
            # No phone — fall back to name so we don't keep obvious dupes,
            # but this never collapses two rows that both HAVE (different) phones.
            if name and name in seen_nameless:
                continue
            if name:
                seen_nameless.add(name)

        deduped.append(row)

    print(f"After dedup: {len(deduped)} unique leads")
    if not deduped:
        print("No leads to write.")
        return

    with FINAL_CSV.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore")
        w.writeheader()
        w.writerows(deduped)

    def score_of(r: dict) -> int:
        try:
            return int(r.get("digital_presence_score") or 99)
        except (TypeError, ValueError):
            return 99

    hot  = sum(1 for r in deduped if score_of(r) <= 30)
    warm = sum(1 for r in deduped if 30 < score_of(r) <= 50)
    ig   = sum(1 for r in deduped if "Instagram only" in (r.get("lead_priority") or ""))
    new  = sum(1 for r in deduped if r.get("business_stage") in ("BRAND NEW", "NEW"))
    print(f"Written to {FINAL_CSV}")
    print(f"HOT: {hot} | WARM: {warm} | Instagram-only/no-site: {ig} | NEW businesses: {new}")


if __name__ == "__main__":
    merge()
