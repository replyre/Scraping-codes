@echo off
REM Small proof run: find 5 qualifying creators, enrich them, print the table.
py -3 discover.py --tier 1 --pages 1 --sample 5 --engine google
py -3 enrich.py --sample 5
py -3 report.py rakhi_creators_enriched.csv --top 10
pause
