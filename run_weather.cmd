@echo off
REM Weather market logger -- invoked by the "Kalshi Weather Logger" scheduled
REM task every 30 minutes, and safe to double-click.
REM
REM Accumulates Kalshi weather prices, NWS forecasts, and settled outcomes into
REM the shared event log, so calibration can be measured PROSPECTIVELY: price
REM and forecast recorded at a known time, outcome recorded when it settles.
REM
REM Why that matters: the first calibration reading came from settled markets
REM plus candlestick history and showed rain priced ~27% resolving ~22%. It
REM survived liquidity and staleness checks, but two thirds of settled markets
REM were excluded for having no candle at the sampling point, and that
REM selection was never explained. Forward-looking collection has no such hole.
REM
REM UNLIKE run_daily.cmd this needs no interactive session -- it drives no
REM browser, only public HTTP APIs (Kalshi + api.weather.gov). Both are free,
REM so no credit budget applies and polling often costs nothing.
REM
REM One pass per invocation, ~2 seconds. The scheduler provides the cadence, so
REM a crash costs one sample rather than the whole session.

cd /d "%~dp0"
if not exist "data\logs" mkdir "data\logs"

REM Player and city names carry non-cp1252 characters; stdout is redirected to
REM a file here, so force UTF-8 or printing dies mid-run. Same trap that broke
REM the 2026-08-25 PrizePicks run.
set PYTHONIOENCODING=utf-8

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM"') do set MONTH=%%d

".venv\Scripts\python.exe" -u -m run.log_weather %* >> "data\logs\weather_%MONTH%.log" 2>&1
