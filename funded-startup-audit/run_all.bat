@echo off
REM ============================================================================
REM  Funded-Startup Stack Audit — full pipeline.
REM
REM  Usage:
REM     run_all.bat            full run (hours; resumable — just re-run it)
REM     run_all.bat 5          smoke test: 5 companies end to end
REM
REM  Every stage writes and flushes each row to disk as it goes, and skips
REM  companies already present in its output. Ctrl+C at any point is safe;
REM  re-running continues where it stopped.
REM ============================================================================
setlocal
set LIMIT=%1
if "%LIMIT%"=="" (set LIM=) else (set LIM=--limit %LIMIT%)

echo.
echo === STAGE 1/6  find funding announcements ==================================
py -3 funding_discovery.py %LIM%
if errorlevel 1 goto :fail

echo.
echo === STAGE 2/6  extract company names ======================================
py -3 extract_companies.py %LIM%
if errorlevel 1 goto :fail

echo.
echo === STAGE 3/6  resolve websites ===========================================
py -3 resolve_sites.py %LIM%
if errorlevel 1 goto :fail

echo.
echo === STAGE 4/6  audit stack (ads / analytics / SEO / CRO) ==================
py -3 audit_stack.py %LIM%
if errorlevel 1 goto :fail

echo.
echo === STAGE 5/6  confirm live ads in the public ad libraries ================
py -3 ad_libraries.py %LIM%
if errorlevel 1 goto :fail

echo.
echo === STAGE 6/6  score gap-first and export ================================
py -3 score_and_export.py
if errorlevel 1 goto :fail

echo.
echo DONE. Open FUNDED_STARTUPS_AUDIT.xlsx  (HOT rows are at the top).
goto :eof

:fail
echo.
echo A stage exited with an error. Everything completed so far is already saved —
echo fix the problem and run run_all.bat again; it resumes, it does not restart.
exit /b 1
