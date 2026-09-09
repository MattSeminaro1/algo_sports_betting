@echo off
REM Watchdog -- 6:30PM, after the 5PM batch has had time to finish.
REM
REM WHY A WRAPPER, WHEN run.stream DELIBERATELY HAS NONE
REM
REM Opposite requirements. The collector is a SERVICE that has to stay killable
REM by the task that started it, and a wrapper's python is a grandchild that
REM Stop-ScheduledTask cannot reach. The watchdog is a one-shot job: it runs,
REM reports and exits, so nothing needs to kill it mid-run and the wrapper is
REM free -- same as run_account.cmd and run_coverage_audit.cmd.
REM
REM WHAT WAS LOST WITHOUT IT
REM
REM The task ran `python -m run.watchdog` directly, so Task Scheduler gave it
REM no console and its findings went to a discarded pipe. The `alerts` table is
REM empty -- it belongs to a different alerting path -- so after the 18:30 run
REM the ONLY record of what fired was the ntfy push on a phone. Investigating
REM "what were the three alerts?" meant re-running the checks and hoping the
REM state had not moved, which for a stale-data alert is precisely the state
REM that keeps moving.
REM
REM It exits 1 when it FINDS something, which is a report and not a crash --
REM see _NONZERO_IS_A_REPORT in run/doctor.py. The exit code is still captured
REM and returned honestly, because the doctor reads Last Result and a wrapper
REM ending on `echo` reports success for every failure.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

set PYTHONIOENCODING=utf-8

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM"') do set MONTH=%%d

echo ================================================================ >> "data\logs\watchdog_%MONTH%.log"
echo RUN START %DATE% %TIME% >> "data\logs\watchdog_%MONTH%.log"
".venv\Scripts\python.exe" -u -m run.watchdog %* >> "data\logs\watchdog_%MONTH%.log" 2>&1
REM Capture BEFORE the echo, and exit with it -- a .cmd exits with the status
REM of its last command, so ending on `echo` reports success for every failure.
set RC=%ERRORLEVEL%
echo RUN END %DATE% %TIME% (exit %RC%) >> "data\logs\watchdog_%MONTH%.log"
exit /b %RC%
