@echo off
REM Daily PrizePicks scan -- invoked by the "PrizePicks Daily 5PM CT" scheduled
REM task, and safe to double-click to run on demand.
REM
REM Runs the FULL job (not --free) on purpose: Section 1 now refuses match data
REM that isn't from today, so a --free run would skip it entirely. When the Odds
REM API quota is exhausted the job still completes -- Section 1 just reports that
REM it was skipped instead of recycling yesterday's slate.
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
