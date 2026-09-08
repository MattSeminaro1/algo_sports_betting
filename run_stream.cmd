@echo off
REM ParlayAPI websocket collector -- the long-running capture service.
REM
REM WHY A WRAPPER AT ALL, WHEN THE TASK COULD CALL PYTHON DIRECTLY
REM
REM It did, and everything the collector says went nowhere. Task Scheduler
REM gives a bare python.exe action no console and no redirection, so:
REM
REM   "+ tennis_atp_us_open came into season"
REM   "~ tennis carried nothing for 2 windows; its slot goes to mma_ufc"
REM   "!! capturing nothing: americanfootball_nfl, tennis_atp"
REM   "parlay ws REFUSED (1013): this key is already streaming"
REM
REM were all written to a discarded pipe. The collector's own report() -- which
REM only runs on a clean exit anyway, and a service is killed rather than
REM exited -- went to the same place. Diagnosing why a sport captured nothing
REM meant re-running it by hand, which is exactly the thing that CANNOT be done
REM here: a second session on this API key is refused wholesale with 1013, so
REM the hand-run measures its own refusal and nothing else.
REM
REM MONTHLY, not daily. This is one continuous process that can run for weeks;
REM a per-day file would be cut wherever the service happened to restart, and
REM the interesting sequence -- a socket going quiet, then losing its slot --
REM spans days. Volume is low: status lines every 5 minutes and an event per
REM subscription change, not the captured rows, which go to the event log.
REM
REM -u so the status line appears while it runs rather than when a buffer
REM happens to flush, which for a service that never exits is never.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

set PYTHONIOENCODING=utf-8

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM"') do set MONTH=%%d

echo ================================================================ >> "data\logs\stream_%MONTH%.log"
echo RUN START %DATE% %TIME% >> "data\logs\stream_%MONTH%.log"
".venv\Scripts\python.exe" -u -m run.stream %* >> "data\logs\stream_%MONTH%.log" 2>&1
REM Capture BEFORE the echo, and exit with it -- a .cmd exits with the status
REM of its last command, so ending on `echo` reports success for every failure.
set RC=%ERRORLEVEL%
echo RUN END %DATE% %TIME% (exit %RC%) >> "data\logs\stream_%MONTH%.log"
exit /b %RC%
