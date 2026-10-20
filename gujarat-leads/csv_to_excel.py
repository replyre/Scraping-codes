"""
Convert a lead CSV to .xlsx for the sales team.

Every cell is written as text, so phone numbers keep their digits instead of
turning into 9.43E+09 the way they do when Excel opens the CSV directly.

Usage:
    py -3 csv_to_excel.py gujarat_leads.csv               # -> gujarat_leads.xlsx
    py -3 csv_to_excel.py in.csv -o Gujarat_Leads_Set4.xlsx
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from openpyxl import Workbook


def convert(src: Path, dst: Path) -> int:
    """Write src to dst as a single-sheet workbook. Returns the data row count."""
    wb = Workbook()
    ws = wb.active
    with src.open(newline="", encoding="utf-8-sig") as f:
        for row in csv.reader(f):
            ws.append(row)
    ws.freeze_panes = "A2"
    wb.save(dst)
    return ws.max_row - 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("file", help="CSV file to convert")
    ap.add_argument("-o", "--output", default=None,
                    help="Output .xlsx path (default: same name, .xlsx extension)")
    args = ap.parse_args()

    src = Path(args.file)
    if not src.exists():
        raise SystemExit(f"{src} — not found")
    dst = Path(args.output) if args.output else src.with_suffix(".xlsx")
    rows = convert(src, dst)
    print(f"Wrote {rows} rows -> {dst}")


if __name__ == "__main__":
    sys.exit(main())
