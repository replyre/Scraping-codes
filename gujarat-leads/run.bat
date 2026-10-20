@echo off
echo ==================================================
echo  North India Local-Business Lead Scraper
echo  Regions (in order): Gujarat, Rajasthan, UP+UK, Delhi NCR
echo  Step 1: Google Maps    (~600 leads)
echo  Step 2: JustDial       (~400 leads)
echo  Step 3: Google Search  (~400 leads, supplementary)
echo  Step 4: Merge + dedup -> ALL_LEADS_FINAL.csv
echo  Step 5: Coverage sheet -> coverage_matrix.csv
echo.
echo  Leads are written to CSV as they are scraped, so you can
echo  stop any step with Ctrl+C without losing scraped leads.
echo ==================================================
echo.

set PY=python
if exist ".venv\Scripts\python.exe" set PY=".venv\Scripts\python.exe"

echo [1/5] Running Google Maps scraper...
%PY% scraper.py
echo.

echo [2/5] Running JustDial scraper...
%PY% justdial_scraper.py
echo.

echo [3/5] Running Google Search scraper...
%PY% google_search_scraper.py
echo.

echo [4/5] Merging and deduplicating...
%PY% merge_leads.py
echo.

echo [5/5] Building coverage sheet...
%PY% coverage_report.py
echo.

echo DONE - open ALL_LEADS_FINAL.csv (leads) and coverage_matrix.csv (what's covered)
pause
