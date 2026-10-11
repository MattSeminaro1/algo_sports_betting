@echo off
REM An INTRADAY board scan, plus the batch bettor acting on what it found.
REM
REM WHY THE BATCH NEEDED MORE THAN ONE RUN A DAY. Paper trading is the only
REM oracle this project has for whether a recommendation was any good, and on
REM 2026-10-11 it held 185 entries from the Elixir bettor against 36 from the
REM batch -- because the Elixir bettor is asked hourly and the batch was asked
REM once, at 17:00. A 5:1 imbalance means the by-source comparison the Paper tab
REM exists for can conclude things about Elixir and nothing about the batch.
REM
REM This does NOT touch the 17:00 task. That run is the closing one: snapshot
REM lines at 17:10, push compare at 17:20 and paper record at 17:25 all read
REM what it writes, and re-pointing any of that at a moving intraday board would
REM change what those three measure. "PrizePicks Daily 5PM CT" stays exactly as
REM it is; this is additional sampling beside it.
REM
REM THE ENTRIES ARE TAGGED `auto`, NOT `push`, and that distinction is the whole
REM reason this is safe. One report a human was sent is a push; four readings of
REM a board that moved between them are a bettor. Recording the latter as the
REM former would report the maximum of several draws as though it were one
REM recommendation -- which is exactly what `max_by(line_edge)` did when it
REM maximised reported edge by selecting the worst-quality book. See
REM run/paper.py::record_today and paperstore's note on the two triggers.
REM
REM COST. ~24 ParlayAPI credits a scan against 1,000,000 a month, so the credits
REM are irrelevant. What is NOT free: each scan drives a headed Chrome through a
REM DataDome check, so this MUST run in an interactive session (see
REM run_daily.cmd) and more scans mean more bot checks. If the profile starts
REM getting challenged, thin the triggers before anything else -- a poisoned
REM .browser_profile costs the evening scan too.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"
set PYTHONIOENCODING=utf-8

call "%~dp0run_daily.cmd" %*
set RC=%ERRORLEVEL%

REM RECORD EVEN IF THE SCAN FAILED, deliberately: the previous report is still
REM on disk and the bettor acting on a stale board is a real (bad) outcome worth
REM recording, whereas skipping would make a failed scan invisible in the paper
REM record. --batch-auto dedupes on the leg set, so re-reading an unchanged
REM report places nothing.
".venv\Scripts\python.exe" -u -m run.paper --batch-auto

REM Exit with the SCAN's code, not the recorder's: the scan is the job this task
REM exists to do, and Task Scheduler's LastTaskResult should say whether it ran.
exit /b %RC%
