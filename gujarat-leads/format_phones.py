"""
Normalise the `phone` column of any lead CSV to bare dialable digits.

Rules (what the sales team asked for): digits only — no "+91", no spaces,
dashes or brackets, and no leading zero (Excel silently eats a leading zero and
mangles the cell).

Usage:
    py -3 format_phones.py                     # cleans gujarat_leads.csv in place
    py -3 format_phones.py a.csv b.csv         # cleans the given files in place
    py -3 format_phones.py in.csv -o out.csv   # writes a separate output file

New leads no longer need this — `lead_writer.clean_phone` is applied at write
time. This exists to fix CSVs produced before that, and as a safety re-run.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from lead_writer import clean_phone


def clean_file(src: Path, dst: Path | None = None) -> tuple[int, int, list[str]]:
    """Rewrite src (or dst) with a cleaned phone column. Returns (rows, changed, bad)."""
    with src.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        if "phone" not in fieldnames:
            raise SystemExit(f"{src.name}: no 'phone' column found")
        rows = list(reader)

    changed = 0
    bad: list[str] = []
    for i, r in enumerate(rows, start=2):     # +2 = header row + 1-indexed
        before = r.get("phone", "") or ""
        after = clean_phone(before)
        if after != before:
            changed += 1
        r["phone"] = after
        if not after or len(after) < 10:
            bad.append(f"row {i}: {r.get('business_name', '?')!r} -> {after or '(empty)'}")

    out = dst or src
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

    return len(rows), changed, bad


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="*", default=None,
                    help="CSV files to clean (default: gujarat_leads.csv)")
    ap.add_argument("-o", "--output", default=None,
                    help="Write to this file instead of editing in place (single input only)")
    args = ap.parse_args()

    files = [Path(p) for p in (args.files or ["gujarat_leads.csv"])]
    if args.output and len(files) != 1:
        raise SystemExit("-o/--output only works with exactly one input file")

    for src in files:
        if not src.exists():
            print(f"SKIP {src} — not found")
            continue
        dst = Path(args.output) if args.output else None
        total, changed, bad = clean_file(src, dst)
        target = dst or src
        print(f"{target.name}: {total} rows, {changed} phone(s) reformatted")
        if bad:
            print(f"  {len(bad)} row(s) with a short/empty phone (check these):")
            for line in bad[:10]:
                print(f"    {line}")
            if len(bad) > 10:
                print(f"    ... and {len(bad) - 10} more")


if __name__ == "__main__":
    sys.exit(main())
