@echo off
echo ==================================================
echo  GUJARAT full run - 7 categories
echo  interior designer / false ceiling / POP ceiling /
echo  architect / photographer / interior decorator /
echo  interior works contractor
echo.
echo  Leads append to gujarat_leads.csv as they are scraped,
echo  then duplicates are removed and the coverage sheet refreshes.
echo ==================================================
echo.
set PY=python
if exist ".venv\Scripts\python.exe" set PY=".venv\Scripts\python.exe"

echo [1/2] Scraping Gujarat (Google Maps)...
%PY% scraper.py --region gujarat --terms "interior designer,false ceiling contractor,POP ceiling contractor,architect,photographer,interior decorator,interior works contractor"
echo.

echo [2/2] Refreshing coverage sheet...
%PY% coverage_report.py
echo.

echo DONE - open gujarat_leads.csv (leads) and coverage_matrix.csv (coverage)
pause
