@echo off
REM Daily PrizePicks account batch -- balances, entries, the two live ledger
REM months, then mine wagers out of the ledger into an entry history.
REM
REM Cheap on purpose: only the CURRENT and PREVIOUS month of the ledger are
REM walked. Older months are immutable, so re-fetching them daily would be 34
REM extra requests for identical bytes. `pp_account --months 36` is the one-off
REM deep backfill.
REM
REM Costs no ParlayAPI credits. It does open a HEADED Chrome to clear
REM DataDome, so like run_daily.cmd this must run in an INTERACTIVE session --
REM never as SYSTEM or "whether user is logged on or not", which has no desktop
REM and poisons .browser_profile with a captcha.
REM
REM Safe to run repeatedly: every write upserts by id, so a missed day
REM self-heals on the next run.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

REM stdout is redirected below, so Python picks the locale encoding (cp1252)
REM for it rather than UTF-8. Player names carry characters cp1252 cannot
REM encode, and that killed a daily run once already.
set PYTHONIOENCODING=utf-8

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set DAY=%%d

echo ================================================================ >> "data\logs\account_%DAY%.log"
echo RUN START %DATE% %TIME% >> "data\logs\account_%DAY%.log"
".venv\Scripts\python.exe" -u -m prediction.pp_account --daily %* >> "data\logs\account_%DAY%.log" 2>&1
REM Capture BEFORE the echo, and exit with it. A .cmd exits with the status of
REM its LAST command, so ending on `echo` discarded Python's exit code and
REM Task Scheduler recorded rc=0 for a job that failed. This one exited 2 with
REM NOT SIGNED IN every morning and the Last Result column read 0 -- and
REM doctor.check_scheduled_tasks reads exactly that column.
set RC=%ERRORLEVEL%
echo RUN END %DATE% %TIME% (exit %RC%) >> "data\logs\account_%DAY%.log"
exit /b %RC%
