# Local-Business Lead Scraper (Gujarat → North India)

Lead generation for selling websites to small local businesses. Scrapes Google
Maps for businesses in a city × category grid, checks each one's online presence
(website, SSL, mobile-ready, meta tags, Instagram/Facebook), and scores it so the
businesses with the **weakest** presence — the easiest website sale — come out on
top. A business that is on Instagram but has no website is ranked hottest.

Started Gujarat-only, now covers a North India priority order:
**Gujarat → Rajasthan → UP + Uttarakhand → Delhi NCR**. The output file is still
named `gujarat_leads.csv` for continuity.

Datasets this produced live in the private data repo, under the matching folder
name: **[`gujarat-leads/`](https://github.com/replyre/Scraped-data/tree/main/gujarat-leads)**.
Nothing scraped is published here.

## Files

| File | What it does |
|---|---|
| `scraper.py` | **Primary source.** Google Maps → `gujarat_leads.csv`. Holds the city lists, region groups and category list (`SEARCH_TERMS`). |
| `justdial_scraper.py` | JustDial → `justdial_leads.csv`. Clicks "Get Phone" and reads the XHR to decode the hidden number. |
| `google_search_scraper.py` | Google local-results tab → `google_search_leads.csv`. Supplementary; Google often hides phones here, so yield is lower. |
| `lead_writer.py` | Shared scoring (`presence_score`, `lead_rank`), the 23-column schema, phone cleaning, and the incremental `LeadWriter`. Change scoring or columns here, once. |
| `browser_utils.py` | Playwright hardening shared by all three: persistent profile, real Chrome, stealth script, human delays, pause-on-captcha. |
| `merge_leads.py` | Merges the three source CSVs into `ALL_LEADS_FINAL.csv`, dedup by phone. |
| `coverage_report.py` | Builds `coverage_matrix.csv` — city × category grid of what has been scraped. |
| `format_phones.py` | Normalises the `phone` column of any CSV to bare digits. Only needed for CSVs from before phone cleaning moved into `lead_writer`. |
| `csv_to_excel.py` | CSV → `.xlsx` with phones kept as text, for the sales team. |
| `run*.bat` | Windows runners (see below). |

## Setup

```powershell
cd gujarat-leads
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium        # first time only; real Chrome is used if installed
```

The `.bat` runners use `.venv\Scripts\python.exe` when it exists, else `python`
on PATH.

### Resume from the existing dataset (do this before scraping more)

The scraper skips every city|category combo it has already done and every
business name it has already seen, using `progress.json`. Without that file it
starts from zero and re-scrapes everything into duplicates. Copy the state from
the data repo into this folder first:

```powershell
# from a clone of replyre/Scraped-data
copy Scraped-data\gujarat-leads\2026-07-gujarat-local-businesses\collection\progress.json  .
copy Scraped-data\gujarat-leads\2026-07-gujarat-local-businesses\gujarat-leads.csv          .\gujarat_leads.csv
```

Copy the CSV too if you want new leads appended to (and deduped against) the
existing master; otherwise the run starts a fresh `gujarat_leads.csv`.

## Running

```powershell
python scraper.py --test                                   # 2 cities, 2 categories, 15 leads — smoke test
python scraper.py --region gujarat                         # Gujarat only, all categories
python scraper.py --region gujarat --limit 2000            # raise the 600-lead cap
python scraper.py --region rajasthan --terms "boutique,gym,cafe"
python coverage_report.py                                  # refresh coverage_matrix.csv
```

| Flag | Meaning |
|---|---|
| `--region` | `gujarat`, `rajasthan`, `upuk`, `ncr`, or `all` (default — all, in priority order) |
| `--terms` | Comma-separated categories, overrides `SEARCH_TERMS` for this run |
| `--limit N` | Stop after N new leads. **Default cap is 600** (`TARGET_LEADS`) — a run stops there even with combos left |
| `--test` | First 2 cities of the region, first 2 categories, stops at 15 leads |

Or double-click a runner:

- `run.bat` — full pipeline: Maps → JustDial → Google Search → merge → coverage sheet
- `run_test.bat` — quick Maps test
- `run_gujarat.bat` / `run_gujarat_test.bat` — Gujarat, the 7 interior/contractor categories

`justdial_scraper.py` and `google_search_scraper.py` take only `--test`.

### What a run writes

| Output | Contents |
|---|---|
| `gujarat_leads.csv` | Cumulative master. Rows are appended and flushed **as they are scraped**, then deduped by phone and sorted best-first at the end of the run. |
| `new_leads/gujarat_leads_<dd-mm-yyyy_hh-mm-ss>.csv` | Only the leads **this run** found — hand this to sales as "the new set". |
| `progress.json` (`jd_` / `gs_` for the other sources) | Done combos + seen names. **Do not delete.** |
| `coverage_matrix.csv` | number = leads found, `0` = searched/none, blank = not covered yet |
| `browser_profile/` | Warmed-up browser session (cookies). Keeps captchas down; never commit it. |

All of these are gitignored. After a run, push the new data to the data repo
(see [After a run](#after-a-run)).

Ctrl+C at any point is safe — every lead already scraped is on disk, and the
next run resumes from `progress.json`.

## How leads are scored

`lead_writer.presence_score` adds points for online presence — website 30, SSL
10, title 5, meta description 10, mobile-ready 10, social links 5, plus up to 15
for review count and 15 for rating. **Lower = weaker presence = better lead.**

| `lead_priority` | Rule |
|---|---|
| `HOT - Instagram only, no website` | Has Instagram, no website — the ideal pitch |
| `HOT - No online presence` | score ≤ 30 |
| `WARM - Poor presence` | 31–50 |
| `MEDIUM - Average presence` | 51–70 |
| `LOW - Decent presence` | > 70 |

`lead_rank` sorts the sheet: Instagram-only first, then new businesses (≤ 50
reviews, `MAX_NEW_REVIEWS`) weakest-first, then established ones. Businesses with
no phone are skipped — they can't be called.

Phones are written as bare digits (no `+91`, spaces or leading zero) because
Excel eats leading zeros.

## Captchas

The browser always opens visibly (headless is off on purpose — it gets flagged faster). If Google or JustDial shows a captcha the
run pauses and prints a prompt — solve it in the open browser window and it
carries on. The persistent `browser_profile/` is what keeps captchas rare; if
it gets large, delete its `Default/Cache`, `Code Cache` and `*ShaderCache`
folders but keep the rest (that's the session).

## Changing targets

All in the CONFIG block at the top of `scraper.py`:

- `GUJARAT_CITIES`, `RAJASTHAN_CITIES`, `UP_UK_CITIES`, `DELHI_NCR_CITIES` — add
  a city to a list; add it to `CITY_STATE` if it isn't covered by its list
- `SEARCH_TERMS` — the category list
- `TARGET_LEADS` — default per-run cap

From the July 2026 Gujarat runs: **beauty parlour, bakery and dental clinic
returned zero** in every city tried — drop them for Gujarat. **Gym and cafe
returned zero in big cities but produced in tier-2 towns**, so keep them for
small-town runs. Builder contractor, boutique, wedding decorator and coaching
classes were the highest yielders.

## After a run

1. `python coverage_report.py`
2. Optional sales copy: `python csv_to_excel.py new_leads\gujarat_leads_<stamp>.csv -o Gujarat_Leads_Set4.xlsx`
3. In the data repo, replace `gujarat-leads.csv` with the new master, and
   `collection/progress.json` + `collection/coverage_matrix.csv` with the new
   ones, then update its README (row counts, coverage, date range). Start a new
   dated folder when you move to a new region.
