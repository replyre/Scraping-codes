@echo off
echo === GUJARAT TEST: 2 cities, 2 of the 7 categories ===
echo Watch gujarat_leads.csv grow row-by-row. Solve any captcha in the browser window.
set PY=python
if exist ".venv\Scripts\python.exe" set PY=".venv\Scripts\python.exe"
%PY% scraper.py --test --region gujarat --terms "interior designer,false ceiling contractor,POP ceiling contractor,architect,photographer,interior decorator,interior works contractor"
pause
