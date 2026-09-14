"""
Build a sales-ready Excel sheet from the main leads CSV.

Workflow this fits into:

    osm_leads.csv  --(make_sales_sheet.py)-->  sales_sheet.xlsx
        ^                                              |
        |                                              v
        +--(update_main_from_sheet.py)--<--  filled sheet from sales

- Adds three columns the salesperson fills in: `selected`, `status`, `notes`.
- Skips rows already worked in a previous round (status set to anything
  other than empty / "New").
- Pretty formatting: frozen header, wrapped text, autofilter, column widths,
  status dropdown, phone-as-text formatting.
- Hidden `osm_id` + `osm_type` columns at the end serve as the merge key
  for update_main_from_sheet.py. They survive Google Sheets upload/download.

Usage:
    python make_sales_sheet.py                          # top 100 fresh leads
    python make_sales_sheet.py --top 250
    python make_sales_sheet.py --in osm_leads.csv --out sales_round2.xlsx
    python make_sales_sheet.py --include-worked         # don't skip worked rows
    python make_sales_sheet.py --top 0                  # all rows, no cap
    python make_sales_sheet.py --split 2                # split rows across 2 files
                                                        # round-robin so each sheet
                                                        # gets a balanced mix
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from typing import Dict, List

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

# ---------- CONFIG ----------
DEFAULT_INPUT = "osm_leads.csv"
DEFAULT_OUTPUT = "sales_sheet.xlsx"
DEFAULT_TOP = 100

# Sales-facing column order. (csv_key, header_label, width, wrap_text, hidden)
COLUMNS = [
    ("selected",   "Selected",        10, False, False),
    ("name",       "Clinic / Doctor", 36, True,  False),
    ("phone",      "Phone",           22, False, False),
    ("amenity",    "Type",            12, False, False),
    ("city",       "City",            13, False, False),
    ("address",    "Address",         48, True,  False),
    ("website",    "Website",         32, True,  False),
    ("email",      "Email",           24, False, False),
    ("status",     "Status",          22, False, False),
    ("notes",      "Notes",           40, True,  False),
    # Hidden merge key — DO NOT EDIT in the sheet:
    ("osm_id",     "osm_id",          14, False, True),
    ("osm_type",   "osm_type",        10, False, True),
]

STATUS_OPTIONS = [
    "New",
    "Contacted",
    "Awaiting Reply",
    "Follow-up Scheduled",
    "Interested",
    "Demo Booked",
    "Not Interested",
    "Do Not Contact",
    "Closed",
]

SELECTED_OPTIONS = ["Yes", "No"]

# Status values that mean "already worked, skip in next batch"
WORKED_STATUSES = {s for s in STATUS_OPTIONS if s != "New"}

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(bold=True, color="FFFFFF", size=11)
HEADER_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)
ROW_ALIGN_WRAP = Alignment(vertical="top", wrap_text=True)
ROW_ALIGN_TOP = Alignment(vertical="top", wrap_text=False)
THIN = Side(style="thin", color="CCCCCC")
CELL_BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
# ----------------------------


def load_rows(path: str, top: int, skip_worked: bool,
              include_no_phone: bool) -> List[Dict[str, str]]:
    with open(path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    if not rows:
        raise SystemExit(f"input has no rows: {path}")

    if skip_worked:
        before = len(rows)
        rows = [
            r for r in rows
            if (r.get("status") or "").strip() not in WORKED_STATUSES
        ]
        print(f"skipped {before - len(rows)} already-worked rows")

    if not include_no_phone:
        rows = [r for r in rows if (r.get("phone") or "").strip()]
    # else: keep all rows — phones-first ordering already handled by sort_by_phone
    if top and top > 0:
        return rows[:top]
    return rows


def build_workbook(rows: List[Dict[str, str]], output: str) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Innovgeist Leads"

    # Header
    for col_idx, (key, label, width, _wrap, hidden) in enumerate(COLUMNS, start=1):
        c = ws.cell(row=1, column=col_idx, value=label)
        c.fill = HEADER_FILL
        c.font = HEADER_FONT
        c.alignment = HEADER_ALIGN
        c.border = CELL_BORDER
        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = width
        if hidden:
            ws.column_dimensions[col_letter].hidden = True

    ws.row_dimensions[1].height = 28

    # Data
    for r_idx, row in enumerate(rows, start=2):
        for col_idx, (key, _label, _width, wrap, _hidden) in enumerate(COLUMNS, start=1):
            existing = (row.get(key) or "").strip()
            if key == "selected":
                value = existing  # preserve any prior 'Yes'/'No'
            elif key == "status":
                value = existing if existing else "New"
            elif key == "notes":
                value = existing
            else:
                value = row.get(key, "") or ""

            cell = ws.cell(row=r_idx, column=col_idx, value=value)
            cell.alignment = ROW_ALIGN_WRAP if wrap else ROW_ALIGN_TOP
            cell.border = CELL_BORDER

            if key == "phone":
                cell.number_format = "@"

    last_col_letter = get_column_letter(len(COLUMNS))
    last_row = len(rows) + 1

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{last_col_letter}{last_row}"

    # Status dropdown
    status_col = next(i for i, c in enumerate(COLUMNS, start=1) if c[0] == "status")
    status_letter = get_column_letter(status_col)
    status_dv = DataValidation(
        type="list",
        formula1='"' + ",".join(STATUS_OPTIONS) + '"',
        allow_blank=True,
        showDropDown=False,  # openpyxl quirk: False shows the dropdown arrow
    )
    status_dv.error = "Pick one of the listed status values"
    status_dv.errorTitle = "Invalid status"
    status_dv.add(f"{status_letter}2:{status_letter}{last_row}")
    ws.add_data_validation(status_dv)

    # Selected dropdown
    sel_col = next(i for i, c in enumerate(COLUMNS, start=1) if c[0] == "selected")
    sel_letter = get_column_letter(sel_col)
    sel_dv = DataValidation(
        type="list",
        formula1='"' + ",".join(SELECTED_OPTIONS) + '"',
        allow_blank=True,
        showDropDown=False,
    )
    sel_dv.add(f"{sel_letter}2:{sel_letter}{last_row}")
    ws.add_data_validation(sel_dv)

    for r in range(2, last_row + 1):
        ws.row_dimensions[r].height = 38

    Path(output).parent.mkdir(parents=True, exist_ok=True)
    wb.save(output)


def split_round_robin(rows: List[Dict[str, str]], n: int) -> List[List[Dict[str, str]]]:
    """Split rows across n buckets in round-robin order.

    Round-robin (rather than slicing into halves) keeps each bucket balanced
    on whatever the input was sorted by — so if `lucknow_contacts.csv` is
    phones-first then alphabetical, each output sheet gets a comparable
    number of phone rows AND a comparable alphabetical spread.
    """
    buckets: List[List[Dict[str, str]]] = [[] for _ in range(n)]
    for i, r in enumerate(rows):
        buckets[i % n].append(r)
    return buckets


def split_output_path(base: str, idx: int, n: int) -> str:
    """sales_lucknow.xlsx + (1, 2) -> sales_lucknow_p1.xlsx, sales_lucknow_p2.xlsx"""
    p = Path(base)
    return str(p.with_name(f"{p.stem}_p{idx}{p.suffix}"))


def main() -> None:
    p = argparse.ArgumentParser(description="Build a sales-ready Excel sheet")
    p.add_argument("--in", dest="input", default=DEFAULT_INPUT,
                   help=f"input CSV (default: {DEFAULT_INPUT})")
    p.add_argument("--out", default=DEFAULT_OUTPUT,
                   help=f"output xlsx (default: {DEFAULT_OUTPUT})")
    p.add_argument("--top", type=int, default=DEFAULT_TOP,
                   help=f"how many fresh rows (default: {DEFAULT_TOP}, 0 = unlimited)")
    p.add_argument("--include-worked", action="store_true",
                   help="don't skip rows that already have a non-New status")
    p.add_argument("--include-no-phone", action="store_true",
                   help="include leads without a phone (e.g. Practo research targets)")
    p.add_argument("--split", type=int, default=1,
                   help="split rows across N output files (round-robin). "
                        "Output files are named <out>_p1.xlsx, <out>_p2.xlsx, ...")
    args = p.parse_args()

    rows = load_rows(args.input, args.top,
                     skip_worked=not args.include_worked,
                     include_no_phone=args.include_no_phone)
    if not rows:
        print("No fresh leads left -- everyone has been worked!")
        return

    if args.split <= 1:
        build_workbook(rows, args.out)
        print(f"wrote {len(rows)} fresh leads -> {args.out}")
    else:
        buckets = split_round_robin(rows, args.split)
        for i, bucket in enumerate(buckets, start=1):
            path = split_output_path(args.out, i, args.split)
            build_workbook(bucket, path)
            with_phone = sum(1 for r in bucket if (r.get("phone") or "").strip())
            print(f"  sheet {i}/{args.split}: {len(bucket)} rows ({with_phone} with phone) -> {path}")
        print(f"wrote {len(rows)} leads across {args.split} sheets")

    print("formatting: frozen header, autofilter, wrapped text, phone-as-text,")
    print("            dropdowns on Selected and Status, default Status='New'.")
    print("hidden: osm_id, osm_type (merge key — leave them alone).")


if __name__ == "__main__":
    main()
