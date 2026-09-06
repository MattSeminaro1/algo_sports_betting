@echo off
REM Daily PrizePicks coverage audit -- 8AM CT.
REM
REM Studies the ParlayAPI sports and market catalogue, compares it against the
REM scraped board, has Claude decide which unmapped stats have an honest
REM market behind them, runs the test suite, commits, pushes, and sends the
REM result to the phone with a Revert button.
REM
REM SELF-CONTAINED. Nothing else has to be running -- no agent daemon, no UI,
REM no bridge. One process, start to finish.
REM
REM 8AM rather than beside the 5PM scan because books post player props on the
REM MORNING of the game; auditing the night before measures a board they have
REM not priced yet and reports gaps that are really just timing.
REM
REM Discovery is free: /v1/sports and /v1/sports/{key}/props/markets are not in
REM /v1/meta/credit-costs, which lists every billable endpoint.
REM
REM It refuses to run on a dirty working tree, so it can never fold someone
REM else's uncommitted work into an unattended commit.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

set PYTHONIOENCODING=utf-8

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set DAY=%%d

echo ================================================================ >> "data\logs\coverage_%DAY%.log"
echo RUN START %DATE% %TIME% >> "data\logs\coverage_%DAY%.log"
".venv\Scripts\python.exe" -u -m run.coverage_audit %* >> "data\logs\coverage_%DAY%.log" 2>&1
REM Capture BEFORE the echo, and exit with it -- a .cmd exits with the status
REM of its last command, so ending on `echo` reports success for every failure.
set RC=%ERRORLEVEL%
echo RUN END %DATE% %TIME% (exit %RC%) >> "data\logs\coverage_%DAY%.log"
exit /b %RC%
