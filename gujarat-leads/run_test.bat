@echo off
echo === TEST MODE: a few cities (Gujarat + Rajasthan), 2 terms ===
echo Watch gujarat_leads.csv grow row-by-row while this runs.
set PY=python
if exist ".venv\Scripts\python.exe" set PY=".venv\Scripts\python.exe"
%PY% scraper.py --test
pause
