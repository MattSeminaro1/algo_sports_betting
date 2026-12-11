@echo off
REM Daily PrizePicks scan -- invoked by the "PrizePicks Daily 5PM CT" scheduled
REM task, and safe to double-click to run on demand.
REM
REM ALWAYS RUNS FRESH. Never --free, and --force-match is passed on every
REM invocation so this scrapes the board AND re-prices against the books every
REM single time, whatever ran earlier today.
REM
REM batch_pickem.daily self-limits to one match per calendar day, which exists
REM to ration a nearly-dry API quota. That policy is deliberately
REM OVERRIDDEN here: reusing a morning match for an evening slate prices
REM tonight's games off hours-old book lines, and a stale price that looks
REM current is worse than no report. --force-match defeats it.
REM
REM Cost of that choice: ~24 credits per run against 1,000,000 a month on the
REM ParlayAPI business plan. Running this by hand several times a day is
REM completely fine -- roughly 40,000 runs would be needed to exhaust a month.
REM
REM This comment used to warn that a few manual runs WOULD exhaust the month,
REM which was true of the old 1000/month free tier and has not been true since
REM the plan changed. It is called out rather than deleted because that warning
REM had been discouraging exactly the thing you should do freely: re-run when
REM the lines have moved.
REM
REM Source is ParlayAPI (~9 credits per league per match).
REM --odds-api falls back to the old The Odds API path if the feed is down.
REM
REM Must run in an INTERACTIVE session: the scraper drives a headed Chrome to
REM clear DataDome. Never run this as SYSTEM / "whether user is logged on or
REM not" -- a headless-looking visit poisons .browser_profile with a captcha.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

REM stdout is redirected to the log below, so Python picks the LOCALE encoding
REM (cp1252) for it, not UTF-8. Player names routinely carry characters cp1252
REM cannot encode -- "Laura Juskaite" with the Lithuanian diacritics broke the
REM 2026-08-25 run -- and printing the report then dies with UnicodeEncodeError
REM AFTER the report file is written but BEFORE the ntfy push, so the run looks
REM silently skipped. Force UTF-8 on the redirected streams.
set PYTHONIOENCODING=utf-8

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set DAY=%%d

echo ================================================================ >> "data\logs\daily_%DAY%.log"
echo RUN START %DATE% %TIME% >> "data\logs\daily_%DAY%.log"
REM --force-match is hardcoded, not left to the scheduled task's arguments, so
REM the freshness guarantee cannot be silently lost by someone editing the task
REM action. %* still forwards extra args (e.g. --odds-api) for manual use.
REM --more-books (operator, 2026-10-20): price against all 11 sportsbooks the
REM live app streams, not just bet365/draftkings/fanatics -- ~120 more credits
REM a run. Measured on one board: 880 exact-line props instead of 364, and NHL
REM and WNBA priced at all. See match.EXTRA_DAILY_BOOKS.
".venv\Scripts\python.exe" -u -m batch_pickem.daily --force-match --more-books %* >> "data\logs\daily_%DAY%.log" 2>&1
REM Capture BEFORE the echo, and exit with it -- a .cmd exits with the status
REM of its last command, so ending on `echo` reports success for every failure.
set RC=%ERRORLEVEL%
echo RUN END %DATE% %TIME% (exit %RC%) >> "data\logs\daily_%DAY%.log"
exit /b %RC%
