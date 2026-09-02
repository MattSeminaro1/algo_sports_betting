@echo off
REM Daily mapping audit -- 8AM CT.
REM
REM Measures how much of the scraped board can actually be priced, probes the
REM books for two-sided markets that would close a gap, and enqueues an
REM instruction for run.agent_daemon when it finds one. The daemon patches
REM league_markets.py, runs the tests, and pushes only if they pass.
REM
REM 8AM rather than alongside the 5PM scan on purpose: books post player props
REM on the morning of the game, so an audit run the night before would measure
REM a board the books have not priced yet and report false gaps.
REM
REM run.agent_daemon MUST be running for a finding to be acted on. Without it
REM the job still audits and queues; the work simply waits.
REM
REM Costs ~3 credits per (league, book) probed -- a handful of runs against a
REM 1,000,000/month business plan.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

set PYTHONIOENCODING=utf-8

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set DAY=%%d

echo ================================================================ >> "data\logs\map_audit_%DAY%.log"
echo RUN START %DATE% %TIME% >> "data\logs\map_audit_%DAY%.log"
".venv\Scripts\python.exe" -u -m run.map_audit %* >> "data\logs\map_audit_%DAY%.log" 2>&1
echo RUN END %DATE% %TIME% (exit %ERRORLEVEL%) >> "data\logs\map_audit_%DAY%.log"
