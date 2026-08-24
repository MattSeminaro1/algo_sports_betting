@echo off
REM Daily PrizePicks scan -- invoked by the "PrizePicks Daily 5PM CT" scheduled
REM task, and safe to double-click to run on demand.
REM
REM Runs the FULL job (no --free) on purpose. The task has TWO triggers (11AM
REM and 5PM CT) off this one action, and scanner.daily now matches at most once
REM per calendar day on its own -- so the morning run spends the credits and the
REM evening run reuses that data. Section 1 refuses match data that isn't from
REM today, and _matched_fresh() accepts same-day, so both runs get a live
REM Section 1. Passing --free here would skip matching entirely and blank it.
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
