@echo off
cd /d "%~dp0"
if not exist colleges.csv (
  echo colleges.csv not found - copy colleges.example.csv to colleges.csv and fill it in.
  pause
  exit /b 1
)
echo [1/2] Harvesting college sites + accreditation PDFs...
py -u harvest.py %*
if errorlevel 1 goto :fail
echo.
echo [2/2] Building the workbook...
py -u build_sheet.py
if errorlevel 1 goto :fail
echo.
echo Done. Open college_contacts.xlsx (contacts_raw.csv has everything, with sources).
pause
exit /b 0

:fail
echo.
echo Something failed above. If it mentions playwright, run once:
echo   py -m playwright install chromium
pause
exit /b 1
