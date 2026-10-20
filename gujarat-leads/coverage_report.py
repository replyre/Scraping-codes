"""
Coverage matrix — which place x category combos have already been scraped.

Builds `coverage_matrix.csv`:
  - one ROW per place (city), grouped by region in priority order
  - one COLUMN per business category
  - each CELL shows what's covered there:
        <number>  = leads found for that place+category
        0         = already searched, but nothing new was found
        (blank)   = NOT covered yet  <-- this is what the next run will pick up

It reads the ACTUAL scraper state (the *_progress.json files record every
city|category combo the scrapers finished, and they skip finished combos on
re-run) plus the lead CSVs, so the sheet is always accurate — you never edit it
by hand. Re-run this any time (it's also step 5 of run.bat) to refresh the view.

Usage:
    py -3 coverage_report.py
"""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

from scraper import (DELHI_NCR_CITIES, GUJARAT_CITIES, NORTH_INDIA_CITIES,
                     RAJASTHAN_CITIES, SEARCH_TERMS, UP_UK_CITIES)
from justdial_scraper import JD_CATEGORIES

LEAD_CSVS = [
    Path("gujarat_leads.csv"),
    Path("justdial_leads.csv"),
    Path("google_search_leads.csv"),
]
PROGRESS_FILES = [
    Path("progress.json"),
    Path("jd_progress.json"),
    Path("gs_progress.json"),
]
OUT = Path("coverage_matrix.csv")

# JustDial records combos by URL slug (e.g. "Beauty-Parlours"); map back to the
# human category label ("beauty parlour") so all sources line up in one grid.
JD_SLUG_LABEL = {slug: label for slug, label in JD_CATEGORIES}


def region_of(city: str) -> str:
    if city in GUJARAT_CITIES:   return "1. Gujarat"
    if city in RAJASTHAN_CITIES: return "2. Rajasthan"
    if city in UP_UK_CITIES:     return "3. UP + Uttarakhand"
    if city in DELHI_NCR_CITIES: return "4. Delhi NCR"
    return "5. Other"


def build() -> None:
    # Columns: SEARCH_TERMS first, then any extra category seen elsewhere.
    categories: list[str] = list(SEARCH_TERMS)
    for _, label in JD_CATEGORIES:
        if label not in categories:
            categories.append(label)

    # Count leads per (city, category) from the actual output CSVs.
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for path in LEAD_CSVS:
        if not path.exists():
            continue
        with path.open(encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                city = (row.get("city") or "").strip()
                cat  = (row.get("search_query") or "").strip()
                if not city:
                    continue
                counts[(city, cat)] += 1
                if cat and cat not in categories:
                    categories.append(cat)

    # Which (city, category) combos were actually attempted (done_combos).
    covered: set[tuple[str, str]] = set()
    for path in PROGRESS_FILES:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for combo in data.get("done_combos", []):
            if "|" not in combo:
                continue
            city, key = combo.split("|", 1)
            label = JD_SLUG_LABEL.get(key, key)   # slug -> label (maps/gs already use labels)
            covered.add((city.strip(), label.strip()))

    # Rows: master city list, plus any city that showed up in data but isn't listed.
    cities: list[str] = list(NORTH_INDIA_CITIES)
    for city, _cat in list(counts.keys()) + list(covered):
        if city not in cities:
            cities.append(city)

    def cell(city: str, cat: str) -> str:
        n = counts.get((city, cat), 0)
        if n > 0:
            return str(n)
        if (city, cat) in covered:
            return "0"          # searched, nothing found
        return ""               # not covered yet

    # Write the sheet.
    header = ["Region", "Place"] + categories + ["TOTAL leads", "Cats covered"]
    col_totals = defaultdict(int)
    total_combos = len(cities) * len(categories)
    covered_combos = 0

    # If coverage_matrix.csv is open in Excel (locked), write to a fallback name
    # instead of crashing.
    out = OUT
    try:
        out.open("a").close()
    except PermissionError:
        out = OUT.with_name("coverage_matrix_new.csv")
        print(f"  ({OUT.name} is open in Excel — writing to {out.name} instead)")

    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Legend:", "number = leads found | 0 = searched, none found | "
                    "blank = NOT covered yet (next run will scrape it)"])
        w.writerow([])
        w.writerow(header)

        for city in cities:
            row_total = 0
            cats_done = 0
            cells = []
            for cat in categories:
                c = cell(city, cat)
                cells.append(c)
                if c not in ("", ):
                    cats_done += 1
                    covered_combos += 1
                    if c.isdigit():
                        n = int(c)
                        row_total += n
                        col_totals[cat] += n
            w.writerow([region_of(city), city] + cells + [row_total, cats_done])

        # Totals row.
        w.writerow([])
        w.writerow(["", "TOTAL leads"] +
                   [col_totals.get(cat, 0) for cat in categories] +
                   [sum(col_totals.values()), ""])

    pct = (covered_combos / total_combos * 100) if total_combos else 0
    print(f"Wrote {out}")
    print(f"  {len(cities)} places x {len(categories)} categories = {total_combos} combos")
    print(f"  covered so far: {covered_combos} ({pct:.0f}%)  |  "
          f"total leads: {sum(col_totals.values())}")
    print(f"  {total_combos - covered_combos} combos still blank — those are what the next run targets.")


if __name__ == "__main__":
    build()
