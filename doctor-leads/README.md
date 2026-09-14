# Doctor / Clinic Lead Scraper

Lead-generation pipeline for pitching clinics: scrape Google's local-pack for
doctors and clinics in a city, clean and dedupe the results, and emit a
sales-ready Excel sheet. No API key and no billing — Playwright drives a real
browser against `udm=1` search results.

Only the Google local-pack scraper turned out to be worth running. OSM (~1% of
rows had a phone), Practo (0% direct, ~2% via a secondary phone search) and
Justdial (blocked/brittle) were tried and dropped; this repo holds only the
working pipeline. Some older data still carries `osm` / `practo` rows from
before they were dropped.

Datasets this produced live in the private data repo, under the matching folder
name: **[`doctor-leads/`](https://github.com/replyre/Scraped-data/tree/main/doctor-leads)**.
Nothing scraped is published here.

## Pipeline

```
google_local_scraper.py              (or a per-city fork, e.g. google_local_scraper_kanpur.py)
   ↓ google_<city>.csv               name, category, address, phone, rating, reviews, query
build_contacts.py
   ↓ <city>_contacts.csv             cleaned, phone-normalized, dentist/dermatologist first
dedupe_contacts.py
   ↓ <city>_contacts_curated.csv     duplicate clinics merged across sources
make_sales_sheet.py
   ↓ sales_<city>.xlsx               dropdowns, frozen header, autofilter
```

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium   # first time only
```

## 1. Scrape

Hits Google's local-pack for a list of specialty + locality queries, scrolls to
lazy-load more cards, and extracts name/category/address/phone/rating/reviews.
Dedupes by phone across the run.

```powershell
python google_local_scraper.py --city Lucknow --out google_lucknow.csv
python google_local_scraper_kanpur.py --out google_kanpur.csv   # Kanpur-tailored query list
```

- **Prefer non-headless (the default).** `--headless` runs invisibly but Google's
  bot detection flags it faster — one run hit a CAPTCHA at ~40 queries headless,
  then finished the rest cleanly non-headless.
- Google still rate-limits hard. On a CAPTCHA block the script stops cleanly and
  saves partial results. Resume with `--skip-queries N` (N = queries already
  run); the phone-dedupe means nothing gets duplicated.
- Polite delays (8–15s between queries); ~30–60 min for a full city query list.
- To add a city: copy `google_local_scraper_kanpur.py`, swap in that city's
  `LOCALITIES` and re-weight `PRIORITY_SPECIALTIES` / `GENERAL_SPECIALTIES`.

## 2. Build the contacts sheet

```powershell
python build_contacts.py --city Kanpur --google google_kanpur.csv --out kanpur_contacts.csv
```

Dedupes by phone (last 10 digits), normalizes to `+91 XXXXX XXXXX`, sorts
dentist/dermatologist rows first.

## 3. Dedupe into a curated sheet

```powershell
python dedupe_contacts.py --in kanpur_contacts.csv --out kanpur_contacts_curated.csv --city Kanpur
```

Step 2 can only dedupe by phone, which misses the common case: the same clinic
scraped from two sources, where only one of them has a phone to match on. This
step also matches on name + address, and **merges** matched rows field by field
instead of dropping them — a clinic found via Google (has the phone) and via OSM
(has the coordinates) becomes one row keeping both, with `source` listing each
contributing source.

Matching is exact on the normalized name, never fuzzy: a surviving duplicate
costs one repeat call, but a wrong merge silently destroys a lead. Real branches
of one chain, on different phone numbers or different addresses, are kept apart.

`--city` also fills the `city` and `amenity` columns that `make_sales_sheet.py`
reads, so `Type` and `City` aren't blank in the Excel output.

## 4. Build the sales Excel sheet

```powershell
python make_sales_sheet.py --in kanpur_contacts_curated.csv --out sales_kanpur.xlsx --top 0 --include-no-phone
python make_sales_sheet.py --in kanpur_contacts_curated.csv --out sales_kanpur.xlsx --split 2   # split across N files
```

Adds `Selected` / `Status` / `Notes` columns with dropdowns, frozen header,
autofilter, phone as text. `--top 0` means no cap; `--include-no-phone` keeps
rows that have no phone number.

Regenerating overwrites the file, so don't re-run it over a sheet the sales team
has already filled in.

## Anti-block hygiene

- random delays between requests
- rotating user agent, `navigator.webdriver` masked
- non-headless by default (less detectable than headless)
- CAPTCHA detection stops the run cleanly instead of hammering a blocked IP
