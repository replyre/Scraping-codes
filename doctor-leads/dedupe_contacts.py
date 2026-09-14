"""
Curate a <city>_contacts.csv into a deduped sheet: merge rows that describe the
same clinic, keeping every populated field.

The contacts CSVs merge three sources (google_local, osm, practo), so the same
clinic often appears more than once — typically a google_local row that has the
phone and an osm row that has lat/lng. build_contacts.py only dedupes by phone,
which cannot catch those: the osm row has no phone to match on.

Three passes, each merging a group into one row rather than dropping rows:

  1. same phone (last 10 digits)                     -> same clinic
  2. no phone, same normalized name + a compatible
     address                                         -> same clinic
  3. no phone, name matches exactly one phoned row
     and their addresses are compatible              -> same clinic

Pass 3 deliberately bails when a name matches several phoned rows: "Acme Dental"
may be three real branches on three phone numbers, and a phoneless "Acme Dental" row
cannot be attributed to one of them, so it stays separate. Same for two phoneless
rows of one chain sitting on different pincodes (Example Hospital 110001/110002)
— incompatible addresses, so pass 2 keeps both.

Matching is exact-on-normalized-name, never fuzzy. "Northside Eye Hospital"
and "Northside Lasik Eye Hospital" therefore survive as two rows. That is the
intended trade: a surviving duplicate costs one repeat call, while a wrong merge
silently destroys a lead — and the same edit distance that would join those two
also joins "Northside Hospital" to "Northside Eye Hospital", which are not the same
place.

Names are NFKC-normalized, which folds the styled unicode Google sometimes
returns ("\U0001d5e6\U0001d5f5\U0001d5ff\U0001d5f6") back to ASCII ("Shri").

Usage:
    python dedupe_contacts.py --in <city>_contacts.csv --out <city>_contacts_curated.csv
    python dedupe_contacts.py --in <city>_contacts.csv --out <city>_contacts_curated.csv --city <City>
"""

from __future__ import annotations

import argparse
import csv
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Sequence

PRIORITY_SPECIALTY_KEYWORDS = ("dent", "derma", "skin")

# Rows are merged field-by-field; these two get special handling.
MULTI_VALUE_FIELDS = ("source",)


def nfkc(s: str) -> str:
    """Fold styled unicode (math bold, fullwidth) back to plain ASCII letters."""
    return unicodedata.normalize("NFKC", s or "").strip()


def norm_key(s: str) -> str:
    """Loose match key: NFKC, lowercased, alphanumerics only, & spelled out.

    OSM writes "Example Medical And Trauma Centre" where Google writes
    "Example Medical & Trauma Centre".
    """
    s = nfkc(s).lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def is_priority_specialty(specialty: str) -> bool:
    s = (specialty or "").lower()
    return any(kw in s for kw in PRIORITY_SPECIALTY_KEYWORDS)


def is_pincode_only(addr: str) -> bool:
    """OSM often gives no street address at all, just a 6-digit pincode."""
    return bool(re.fullmatch(r"\s*\d{6}\s*", addr or ""))


def addresses_compatible(a: str, b: str) -> bool:
    """True if these two addresses could describe the same place.

    "B-12" vs "B-12, Example Colony, Example Nagar" is one place recorded at two
    levels of detail, so nesting counts as compatible. Two bare pincodes are only
    compatible if identical — 110001 and 110002 are different places. A bare
    pincode against a street address is not comparable at all, so it defers to the
    name match rather than blocking it.
    """
    pa, pb = is_pincode_only(a), is_pincode_only(b)
    if pa and pb:
        return a.strip() == b.strip()
    ka, kb = norm_key(a), norm_key(b)
    if not ka or not kb:
        return True
    if pa or pb:
        return True
    return ka in kb or kb in ka


def cluster_by_address(rows: Sequence[Dict[str, str]]) -> List[List[Dict[str, str]]]:
    """Greedily group same-named rows whose addresses are mutually compatible."""
    clusters: List[List[Dict[str, str]]] = []
    for r in sorted(rows, key=richness, reverse=True):
        for c in clusters:
            if all(addresses_compatible(r.get("address", ""), m.get("address", "")) for m in c):
                c.append(r)
                break
        else:
            clusters.append([r])
    return clusters


def merge_group(rows: Sequence[Dict[str, str]], fields: Sequence[str]) -> Dict[str, str]:
    """Collapse rows describing one clinic, keeping every populated field.

    First non-empty value wins per field, so order the group richest-first before
    calling. `source` accumulates every distinct source instead, so a merged row
    still shows it came from e.g. google_local+osm.
    """
    merged: Dict[str, str] = {}
    for f in fields:
        if f in MULTI_VALUE_FIELDS:
            seen: List[str] = []
            for r in rows:
                for part in (r.get(f) or "").split(";"):
                    part = part.strip()
                    if part and part not in seen:
                        seen.append(part)
            merged[f] = ";".join(seen)
            continue
        for r in rows:
            v = (r.get(f) or "").strip()
            if v:
                merged[f] = nfkc(v) if f == "name" else v
                break
        else:
            merged[f] = ""
    return merged


def richness(r: Dict[str, str]) -> int:
    """How many fields this row actually populates — richest row leads a merge."""
    return sum(1 for v in r.values() if (v or "").strip())


def dedupe(rows: List[Dict[str, str]], fields: Sequence[str]) -> tuple[List[Dict[str, str]], Dict[str, int]]:
    stats = {"input": len(rows), "by_phone": 0, "by_name_addr": 0, "into_phoned": 0}

    # --- pass 1: same phone ---
    phoned: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    phoneless: List[Dict[str, str]] = []
    for r in rows:
        pc = (r.get("phone_clean") or "").strip()
        (phoned[pc] if pc else phoneless).append(r)

    by_phone: Dict[str, Dict[str, str]] = {}
    for pc, group in phoned.items():
        stats["by_phone"] += len(group) - 1
        by_phone[pc] = merge_group(sorted(group, key=richness, reverse=True), fields)

    # --- pass 2: no phone, same name + compatible address ---
    grouped: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    for r in phoneless:
        grouped[norm_key(r.get("name", ""))].append(r)

    survivors: List[Dict[str, str]] = []
    for group in grouped.values():
        for cluster in cluster_by_address(group):
            stats["by_name_addr"] += len(cluster) - 1
            survivors.append(merge_group(cluster, fields))

    # --- pass 3: fold a phoneless row into the single phoned row of that name ---
    name_index: Dict[str, List[str]] = defaultdict(list)
    for pc, r in by_phone.items():
        name_index[norm_key(r.get("name", ""))].append(pc)

    kept: List[Dict[str, str]] = []
    for r in survivors:
        candidates = name_index.get(norm_key(r.get("name", "")), [])
        if len(candidates) == 1:
            target = by_phone[candidates[0]]
            if addresses_compatible(r.get("address", ""), target.get("address", "")):
                by_phone[candidates[0]] = merge_group([target, r], fields)
                stats["into_phoned"] += 1
                continue
        kept.append(r)

    final = list(by_phone.values()) + kept
    final.sort(key=lambda r: (
        0 if is_priority_specialty(r.get("specialty", "")) else 1,
        0 if (r.get("phone_clean") or "").strip() else 1,
        norm_key(r.get("name", "")),
    ))
    stats["output"] = len(final)
    stats["removed"] = stats["input"] - stats["output"]
    return final, stats


def main() -> None:
    p = argparse.ArgumentParser(description="Dedupe a contacts CSV into a curated sheet")
    p.add_argument("--in", dest="inp", required=True, help="input <city>_contacts.csv")
    p.add_argument("--out", required=True, help="output curated CSV")
    p.add_argument("--city", default="", help="fill a city column on every row")
    args = p.parse_args()

    src = Path(args.inp)
    if not src.exists():
        raise SystemExit(f"missing: {src}")

    with src.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    if not rows:
        raise SystemExit(f"input has no rows: {src}")

    final, stats = dedupe(rows, fields)

    out_fields = list(fields)
    if args.city:
        # make_sales_sheet.py reads `city` and `amenity`; the contacts CSVs carry
        # neither, which is why Type/City came out blank in the old sales sheets.
        for extra in ("city", "amenity"):
            if extra not in out_fields:
                out_fields.append(extra)
        for r in final:
            r["city"] = args.city
            r["amenity"] = r.get("specialty", "")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=out_fields)
        w.writeheader()
        for r in final:
            w.writerow({k: r.get(k, "") for k in out_fields})

    with_phone = sum(1 for r in final if (r.get("phone_clean") or "").strip())
    priority = sum(1 for r in final if is_priority_specialty(r.get("specialty", "")))
    print(f"IN:                   {stats['input']}")
    print(f"  merged by phone:    {stats['by_phone']}")
    print(f"  merged name+addr:   {stats['by_name_addr']}")
    print(f"  folded into phoned: {stats['into_phoned']}")
    print(f"OUT:                  {stats['output']}  (-{stats['removed']})")
    print(f"  with phone:         {with_phone}")
    print(f"  dentist/derm:       {priority}")
    print(f"-> {out_path}")


if __name__ == "__main__":
    main()
