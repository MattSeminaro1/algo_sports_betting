@echo off
REM Daily PrizePicks scan -- invoked by the "PrizePicks Daily 5PM CT" scheduled
REM task, and safe to double-click to run on demand.
REM
REM Runs the FULL job (no --free) on purpose. The task fires ONCE a day --
REM 5PM CT Mon-Fri, 11AM CT Sat/Sun -- so every run needs a fresh match.
REM Section 1 refuses match data that isn't from today, so passing --free would
REM skip matching and blank it.
REM
REM scanner.daily also self-limits to one match per calendar day. That is a
REM no-op for the scheduled run (one run, one match), but it means a SECOND
REM on-demand run by double-clicking this file will REUSE the scheduled run's
REM data rather than refresh it. Pass --force-match to override.
REM
REM Source is ParlayAPI (~12 credits per league per match, 1000/month free).
REM --odds-api falls back to the old The Odds API path if the feed is down.
REM
REM Must run in an INTERACTIVE session: the scraper drives a headed Chrome to
REM clear DataDome. Never run this as SYSTEM / "whether user is logged on or
REM not" -- a headless-looking visit poisons .browser_profile with a captcha.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set DAY=%%d

echo ================================================================ >> "data\logs\daily_%DAY%.log"
echo RUN START %DATE% %TIME% >> "data\logs\daily_%DAY%.log"
REM %* forwards any args from the scheduled task (e.g. --free while the Odds
REM API quota is exhausted). Drop the arg from the task action to go back to
REM full runs after the quota resets on the 1st.
".venv\Scripts\python.exe" -u -m scanner.daily %* >> "data\logs\daily_%DAY%.log" 2>&1
echo RUN END %DATE% %TIME% (exit %ERRORLEVEL%) >> "data\logs\daily_%DAY%.log"
