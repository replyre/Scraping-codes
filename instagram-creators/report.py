"""
Summarise a creator CSV and write the outreach shortlist.

Prints the funnel (how many HOT / WARM / COLD / REJECT, how many reachable, how
many we genuinely could not size) plus a table of the best rows, and writes
`shortlist.csv` containing only creators worth messaging — in-band, reachable,
and probably female.

The "unknown" counts are printed on purpose: they are the honest measure of how
much of this list is still unverified.

Usage:
    py -3 report.py                                # defaults to the enriched CSV
    py -3 report.py rakhi_creators.csv             # Stage 1 output
    py -3 report.py --top 25 --min-female 0.5
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from creator_writer import (
    FIELDNAMES,
    IDEAL_FOLLOWERS,
    MAX_FOLLOWERS,
    MIN_FOLLOWERS,
    sort_key,
)

SHORTLIST_CSV = Path("shortlist.csv")


def _int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return -1


def _float(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def load(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def print_table(rows: list[dict], limit: int) -> None:
    print(f"{'RANK':<7} {'HANDLE':<24} {'FOLLOWERS':>9} {'F?':>5}  "
          f"{'TAGS':<22} {'PHONE':<13} EMAIL")
    print("-" * 122)
    for r in rows[:limit]:
        print(f"{r['outreach_rank']:<7} "
              f"@{r['handle'][:23]:<23} "
              f"{r['followers_display']:>9} "
              f"{r['female_confidence']:>5}  "
              f"{r['niche_tags'][:21]:<22} "
              f"{(r.get('phone') or '-'):<13} "
              f"{r['email'] or '-'}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv_path", nargs="?", default="rakhi_creators_enriched.csv")
    p.add_argument("--top", type=int, default=20, help="rows to print")
    p.add_argument("--min-female", type=float, default=0.6,
                   help="female_confidence floor for the shortlist")
    args = p.parse_args()

    path = Path(args.csv_path)
    if not path.exists():
        fallback = Path("rakhi_creators.csv")
        if fallback.exists():
            print(f"({path} not found — reading {fallback} instead)\n")
            path = fallback
        else:
            sys.exit(f"! {path} not found — run `py -3 discover.py` first.")

    rows = load(path)
    if not rows:
        sys.exit(f"! {path} is empty.")
    rows.sort(key=sort_key)

    ranks: dict[str, int] = {}
    quality: dict[str, int] = {}
    reachable = unsized = 0
    for r in rows:
        ranks[r["outreach_rank"]] = ranks.get(r["outreach_rank"], 0) + 1
        q = r.get("data_quality") or "unknown"
        quality[q] = quality.get(q, 0) + 1
        if r.get("email") or r.get("phone"):
            reachable += 1
        if _int(r.get("followers")) < 0:
            unsized += 1

    print(f"=== {path.name} — {len(rows)} creators ===\n")
    print(f"  HOT    {ranks.get('HOT', 0):>5}   reachable, near "
          f"{IDEAL_FOLLOWERS // 1000}k, probably female")
    print(f"  WARM   {ranks.get('WARM', 0):>5}   reachable + in-band, but "
          f"further from {IDEAL_FOLLOWERS // 1000}k or gender less clear")
    print(f"  COLD   {ranks.get('COLD', 0):>5}   in-band but DM-only "
          f"(no email/phone), or probably not female")
    print(f"  REJECT {ranks.get('REJECT', 0):>5}   outside "
          f"{MIN_FOLLOWERS:,}-{MAX_FOLLOWERS:,}, or size unreadable")
    print()
    with_email = sum(1 for r in rows if r.get("email"))
    with_phone = sum(1 for r in rows if r.get("phone"))
    print(f"  reachable (email or phone) : {reachable}/{len(rows)}"
          f"   (email {with_email}, phone {with_phone})")
    print(f"  follower count UNKNOWN     : {unsized}/{len(rows)}"
          f"   <- unverified, do NOT count these as leads")
    print(f"  data quality               : "
          + ", ".join(f"{k}={v}" for k, v in sorted(quality.items())))
    print("      serp_only = follower count is the engine's rounded figure "
          "(e.g. '1L+'); run enrich.py for the exact number")

    in_band = [r for r in rows
               if MIN_FOLLOWERS <= _int(r.get("followers")) <= MAX_FOLLOWERS]
    sweet = [r for r in in_band
             if 60_000 <= _int(r["followers"]) <= 200_000]
    print(f"  in the {MIN_FOLLOWERS // 1000}k-{MAX_FOLLOWERS // 1000}k band"
          f"      : {len(in_band)}")
    print(f"  near {IDEAL_FOLLOWERS // 1000}k (60k-200k)        : {len(sweet)}")

    shortlist = [
        r for r in rows
        if r["outreach_rank"] in ("HOT", "WARM")
        and _float(r.get("female_confidence")) >= args.min_female
    ]

    print(f"\n=== TOP {min(args.top, len(rows))} ===\n")
    print_table(rows, args.top)

    with SHORTLIST_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore")
        w.writeheader()
        w.writerows(shortlist)

    print(f"\nshortlist: {len(shortlist)} creators "
          f"(HOT/WARM with female_confidence >= {args.min_female}) "
          f"-> {SHORTLIST_CSV}")
    borderline = [r for r in rows
                  if 0.35 <= _float(r.get("female_confidence")) <= 0.65]
    if borderline:
        print(f"note: {len(borderline)} rows have an ambiguous gender guess "
              f"(0.35-0.65) — eyeball those before messaging.")


if __name__ == "__main__":
    main()
