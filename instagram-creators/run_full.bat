@echo off
REM Full run. Resumable — safe to close and re-launch; nothing already scraped is lost.
REM Stage 1 is the slow part (search engines); Stage 2 is deliberately polite to Instagram.
py -3 discover.py --tier 3 --pages 3 --engine google
py -3 enrich.py --delay 4
py -3 report.py rakhi_creators_enriched.csv --top 40
pause
