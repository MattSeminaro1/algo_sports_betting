@echo off
REM Run one agent's standing task.  Usage: run_agent.cmd <name>
REM
REM ONE WRAPPER FOR EVERY AGENT, not four near-identical ones. The agents differ
REM in their prompt and scope, which live in agents/registry.py; they do not
REM differ in how they are launched, and four copies of this file would be four
REM places to fix the next logging bug.
REM
REM WHY A WRAPPER AT ALL, same as run_watchdog.cmd and run_coverage_audit.cmd:
REM Task Scheduler gives the task no console, so without one everything the run
REM says goes to a discarded pipe. The agent's report lands in data\agents\
REM either way, but stderr -- where "rate limited", "claude CLI not found",
REM "REJECTED (out of scope)" and the budget line come out -- would be lost, and
REM those are exactly the failures that look like an agent having nothing to say.
REM
REM Each agent gets its own monthly log so one chatty agent does not bury the
REM rest, and so "what did the writer do in September" is one file.

if "%~1"=="" (
  echo usage: run_agent.cmd ^<agent^>  1>&2
  exit /b 2
)

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

set PYTHONIOENCODING=utf-8

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM"') do set MONTH=%%d

echo ================================================================ >> "data\logs\agent_%~1_%MONTH%.log"
echo RUN START %DATE% %TIME% >> "data\logs\agent_%~1_%MONTH%.log"
".venv\Scripts\python.exe" -u -m agents run %~1 >> "data\logs\agent_%~1_%MONTH%.log" 2>&1
REM Capture BEFORE the echo, and exit with it -- a .cmd exits with the status of
REM its last command, so ending on `echo` reports success for every failure.
set RC=%ERRORLEVEL%
echo RUN END %DATE% %TIME% (exit %RC%) >> "data\logs\agent_%~1_%MONTH%.log"
exit /b %RC%
