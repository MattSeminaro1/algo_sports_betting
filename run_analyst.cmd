@echo off
REM The daily analyst -- 10:05, so it reads a settled archive and finishes
REM before the 10:30 digest that quotes it.
REM
REM ORDER IS THE WHOLE REASON FOR THIS TIME. settle_outcomes runs at 10:20 and
REM backfill at 10:50, so an analyst at 11:00 would read a fuller archive --
REM but the digest at 10:30 would then quote YESTERDAY's report while calling
REM it today's. A slightly staler read that is actually delivered beats a
REM fresher one nobody sees. run/digest.py prints the report's age next to it
REM so the staleness is visible rather than implied.
REM
REM WHY A WRAPPER, same as run_watchdog.cmd and run_coverage_audit.cmd: Task
REM Scheduler gives the task no console, so without one the report goes to a
REM discarded pipe. The markdown lands in data\agents\ regardless, but the
REM stderr -- which is where "rate limited", "claude CLI not found" and
REM "langfuse trace skipped" come out -- would be lost, and those are exactly
REM the failures that look like the agent having nothing to say.
REM
REM It runs on the Claude Code subscription, not an API key, so a run costs no
REM money. What it does consume is the shared session quota, which is why this
REM is at 10:05 and not in the evening when the box's owner is likely working.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

set PYTHONIOENCODING=utf-8

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM"') do set MONTH=%%d

echo ================================================================ >> "data\logs\analyst_%MONTH%.log"
echo RUN START %DATE% %TIME% >> "data\logs\analyst_%MONTH%.log"
".venv\Scripts\python.exe" -u -m agents.analyst %* >> "data\logs\analyst_%MONTH%.log" 2>&1
REM Capture BEFORE the echo, and exit with it -- a .cmd exits with the status
REM of its last command, so ending on `echo` reports success for every failure.
set RC=%ERRORLEVEL%
echo RUN END %DATE% %TIME% (exit %RC%) >> "data\logs\analyst_%MONTH%.log"
exit /b %RC%
