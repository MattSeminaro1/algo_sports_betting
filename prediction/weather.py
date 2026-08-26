"""Kalshi weather markets and the NWS forecast that settles them.

The one corner of Kalshi we have not shown to be efficient. Unlike sports --
where eleven sportsbooks already publish a sharp consensus and Kalshi sits
within half a cent of Pinnacle -- weather has a free, skill-scored public
reference (NOAA/NWS) and no betting industry arbitraging it.

RECORD RAW, DERIVE LATER
------------------------
Every NWS period is stored verbatim with its own start/end times, and the
Kalshi book is stored as bid/ask, never as a computed edge. A first pass at
this comparison produced a confident one-sided signal that turned out to be a
mismatched event window: the market settles on precipitation across a whole
CALENDAR DAY at a station, while NWS publishes PoP per 12-hour period, so
comparing them understated the forecast on every single row. Storing the
derived number would have baked that error permanently into the history.
Storing the periods means the fix is a re-read.

SAME-DAY MARKETS ARE NOT FORECASTS
----------------------------------
By mid-afternoon a same-day market prices what ALREADY HAPPENED -- OKC quoted
0.99 against a 12% forecast on 2026-08-26 because it had already rained. Those
carry nearly all the volume, so they matter, but pricing them needs observed
precipitation-to-date, not a forecast. `resolved_risk` flags them so analysis
can separate the two regimes instead of averaging a real market with a settled
one.
"""

from __future__ import annotations

import datetime
from typing import Any, Iterator

from curl_cffi import requests

from shared.envelope import QUOTE, Envelope, make

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
NWS = "https://api.weather.gov"
UA = {"User-Agent": "algo-sports-betting/1.0 (personal research)"}

VENUE_KALSHI = "kalshi_weather"
VENUE_NWS = "nws"

# Kalshi ticker suffix -> (lat, lon, city). Coordinates are the reporting
# station's, not downtown: these markets settle on a specific station's
# observation, and a city-centre grid point can differ by a degree or more.
CITIES: dict[str, tuple[float, float, str]] = {
    "AUS": (30.1945, -97.6699, "Austin"),
    "ATL": (33.6301, -84.4418, "Atlanta"),
    "CHI": (41.7868, -87.7522, "Chicago"),
    "DAL": (32.8471, -96.8517, "Dallas"),
    "DEN": (39.8467, -104.6562, "Denver"),
    "HOU": (29.9902, -95.3368, "Houston"),
    "MIA": (25.7906, -80.3164, "Miami"),
    "NOLA": (29.9934, -90.2581, "New Orleans"),
    "OKC": (35.3931, -97.6007, "Oklahoma City"),
    "SATX": (29.5337, -98.4698, "San Antonio"),
    "LAX": (33.9382, -118.3866, "Los Angeles"),
    "NY": (40.7794, -73.8803, "New York"),
    "PHIL": (39.8683, -75.2311, "Philadelphia"),
}

# Weather series worth tracking, highest 24h volume first as measured
# 2026-08-26. KXRAIN is binary and maps directly onto NWS PoP; the temperature
# ladders need a distribution and are recorded for later work.
SERIES = ["KXRAIN", "KXHIGHLAX", "KXHIGHMIA", "KXHIGHCHI", "KXHIGHDEN",
          "KXHIGHTDAL", "KXHIGHTOKC", "KXHIGHTHOU"]

_grid_cache: dict[tuple[float, float], str] = {}


def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- Kalshi side

def kalshi_markets(series: str) -> list[dict]:
    """Open markets for one weather series."""
    r = requests.get(f"{KALSHI}/markets",
                     params={"series_ticker": series, "status": "open",
                             "limit": 200},
                     impersonate="chrome", timeout=40)
    if r.status_code != 200:
        raise RuntimeError(f"kalshi {series} -> {r.status_code}")
    return r.json().get("markets", [])


def settled_markets(series: str, limit: int = 200) -> list[dict]:
    """Recently settled markets, for scoring forecasts against outcomes.

    Calibration is the whole point of this logger, and it cannot be measured
    without knowing what actually happened.
    """
    r = requests.get(f"{KALSHI}/markets",
                     params={"series_ticker": series, "status": "settled",
                             "limit": limit},
                     impersonate="chrome", timeout=40)
    if r.status_code != 200:
        return []
    return r.json().get("markets", [])


def parse_ticker(ticker: str) -> tuple[str | None, datetime.date | None]:
    """'KXRAIN-26AUG27-AUS' -> ('AUS', date(2026, 8, 27))."""
    parts = (ticker or "").split("-")
    if len(parts) < 3:
        return None, None
    code = parts[2]
    try:
        return code, datetime.datetime.strptime(parts[1], "%y%b%d").date()
    except ValueError:
        return code, None


# ------------------------------------------------------------------- NWS side

def nws_forecast(lat: float, lon: float) -> list[dict]:
    """Forecast periods for a point, each with its own window and PoP.

    Two calls: /points resolves the grid (cached -- it never changes for a
    fixed coordinate), then the gridpoint forecast itself.
    """
    key = (round(lat, 4), round(lon, 4))
    url = _grid_cache.get(key)
    if url is None:
        p = requests.get(f"{NWS}/points/{lat},{lon}", headers=UA, timeout=30)
        if p.status_code != 200:
            raise RuntimeError(f"nws points -> {p.status_code}")
        url = p.json()["properties"]["forecast"]
        _grid_cache[key] = url
    fc = requests.get(url, headers=UA, timeout=30)
    if fc.status_code != 200:
        raise RuntimeError(f"nws forecast -> {fc.status_code}")
    out = []
    for per in fc.json()["properties"]["periods"]:
        out.append({
            "number": per.get("number"),
            "name": per.get("name"),
            "start": per.get("startTime"),
            "end": per.get("endTime"),
            "is_daytime": per.get("isDaytime"),
            "temp": per.get("temperature"),
            "temp_unit": per.get("temperatureUnit"),
            "pop": (per.get("probabilityOfPrecipitation") or {}).get("value"),
            "short": per.get("shortForecast"),
        })
    return out


# ---------------------------------------------------------------- envelopes

def market_envelopes(series: str) -> Iterator[Envelope]:
    """One QUOTE per open weather market."""
    now = datetime.datetime.now(datetime.timezone.utc)
    for m in kalshi_markets(series):
        ya, yb = _f(m.get("yes_ask_dollars")), _f(m.get("yes_bid_dollars"))
        if ya <= 0 or yb <= 0:
            continue
        ticker = m.get("ticker", "")
        code, day = parse_ticker(ticker)
        # A market whose event day has begun is pricing partly-known facts.
        # Flagged rather than filtered: it holds most of the volume.
        resolved_risk = bool(day and day <= now.date())
        yield make(VENUE_KALSHI, QUOTE, ticker, {
            "series": series, "city_code": code,
            "event_date": day.isoformat() if day else None,
            "title": m.get("title"), "sub_title": m.get("yes_sub_title"),
            "yes_bid": yb, "yes_ask": ya,
            "no_bid": _f(m.get("no_bid_dollars")),
            "no_ask": _f(m.get("no_ask_dollars")),
            "volume_24h": _f(m.get("volume_24h_fp")),
            "open_interest": _f(m.get("open_interest_fp")),
            "close_time": m.get("close_time"),
            "resolved_risk": resolved_risk,
            "rules": (m.get("rules_primary") or "")[:400],
        })


def forecast_envelopes(codes: list[str] | None = None) -> Iterator[Envelope]:
    """One QUOTE per city carrying every forecast period verbatim."""
    for code in (codes or list(CITIES)):
        lat, lon, label = CITIES[code]
        try:
            periods = nws_forecast(lat, lon)
        except Exception as e:
            print(f"  nws {label}: {type(e).__name__}: {str(e)[:70]}")
            continue
        yield make(VENUE_NWS, QUOTE, code, {
            "city": label, "lat": lat, "lon": lon,
            # Raw periods, not a combined probability -- see module docstring.
            "periods": periods,
        })


def settlement_envelopes(series: str) -> Iterator[Envelope]:
    """One QUOTE per settled market, carrying the actual outcome."""
    for m in settled_markets(series):
        ticker = m.get("ticker", "")
        code, day = parse_ticker(ticker)
        result = m.get("result")
        if not result:
            continue
        yield make(VENUE_KALSHI, QUOTE, f"{ticker}#settled", {
            "series": series, "city_code": code,
            "event_date": day.isoformat() if day else None,
            "settled": True, "result": result,
            "last_price": _f(m.get("last_price_dollars")),
            "volume": _f(m.get("volume_fp")),
        })


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")

    print("--- Kalshi KXRAIN ---")
    envs = list(market_envelopes("KXRAIN"))
    print(f"  {len(envs)} markets")
    for e in envs[:3]:
        p = e.payload
        print(f"    {e.venue_id:<24} {p['yes_bid']:.2f}/{p['yes_ask']:.2f} "
              f"vol {p['volume_24h']:7.0f}  resolved_risk={p['resolved_risk']}")
    print(f"    rules: {envs[0].payload['rules'][:110]}" if envs else "")

    print("\n--- NWS ---")
    fes = list(forecast_envelopes(["AUS", "CHI"]))
    for e in fes:
        p = e.payload
        print(f"  {p['city']}: {len(p['periods'])} periods")
        for per in p["periods"][:3]:
            print(f"    {per['name']:<16} {str(per['start'])[:16]} "
                  f"daytime={per['is_daytime']}  pop={per['pop']}  "
                  f"temp={per['temp']}{per['temp_unit']}")

    print("\n--- settled (for calibration) ---")
    ses = list(settlement_envelopes("KXRAIN"))
    print(f"  {len(ses)} settled markets")
    for e in ses[:4]:
        p = e.payload
        print(f"    {e.venue_id:<32} {p['event_date']}  result={p['result']}  "
              f"last {p['last_price']:.2f}")
