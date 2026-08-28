"""Kalshi player props as a FREE pricing reference.

No API key, no credits, no quota. Where Kalshi lists a market it is a real
exchange price -- measured against Pinnacle earlier in this project at a 0.04c
median difference, i.e. as sharp as the sharpest book we have.

WHY IT CANNOT REPLACE THE SPORTSBOOK FEED
-----------------------------------------
Coverage, measured 2026-08-27 against a 3765-leg standard-tier board:

    PrizePicks (league, stat) combinations on the board : 215
    Kalshi has a daily player-prop series for           :   7
    board legs in those combinations           : 227 / 3765  (6.0%)

Kalshi prices WNBA points/rebounds/assists/3PT and MLB home runs/RBIs/total
bases, plus some NFL yardage. It lists nothing for the board's biggest
categories -- CS2 map kills, NFL-season markets, college receiving, hitter
fantasy score. So it is a supplement, not a substitute: free confirmation on
the slice it covers, silence everywhere else.

TWO TRAPS, BOTH MEASURED
------------------------
1. WIDE MARKETS. Many quotes are 30c+ apart, and differencing against a mid
   that wide measures the spread, not the price. Two of this project's false
   signals came from exactly that. MAX_SPREAD rejects them.
2. RESOLVED-IN-ALL-BUT-NAME. Of 95 tight MLB total-bases markets, 46 sat at or
   beyond 95c/5c -- games effectively decided, carrying no information about a
   line. Reported separately rather than averaged in.

Kalshi's "N+" title form is an EXACT match for a book's "over N-0.5" on an
integer stat, so the join needs no approximation.
"""

from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass

from curl_cffi import requests

from shared.names import name_key

BASE = "https://api.elections.kalshi.com/trade-api/v2"

# Per-game player-prop series. Season futures and "leader" markets are
# deliberately excluded: they describe a whole season, not tonight's line.
SERIES: dict[str, tuple[str, str]] = {
    "KXWNBAPTS": ("WNBA", "Points"),
    "KXWNBAREB": ("WNBA", "Rebounds"),
    "KXWNBAAST": ("WNBA", "Assists"),
    "KXWNBA3PT": ("WNBA", "3-PT Made"),
    "KXMLBHR": ("MLB", "Home Runs"),
    "KXMLBRBI": ("MLB", "RBIs"),
    "KXMLBTB": ("MLB", "Total Bases"),
    "KXNFLPASSYDS": ("NFL", "Pass Yards"),
    "KXNFLRECYDS": ("NFL", "Receiving Yards"),
}

# Beyond this the mid is a spread measurement, not a price.
MAX_SPREAD = 0.04
# At or past these the market is effectively decided and says nothing about a
# line. Kept but flagged, never silently averaged in.
EXTREME_HI, EXTREME_LO = 0.95, 0.05

_CACHE: dict[str, tuple[float, list]] = {}
CACHE_TTL = 120.0


@dataclass(frozen=True)
class KalshiQuote:
    player: str
    league: str
    stat: str
    line: float          # book-equivalent line: "N+" is over (N - 0.5)
    bid: float
    ask: float
    volume: float
    close_date: str

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    @property
    def spread_c(self) -> float:
        return (self.ask - self.bid) * 100

    @property
    def extreme(self) -> bool:
        return self.mid >= EXTREME_HI or self.mid <= EXTREME_LO

    def __str__(self) -> str:
        return (f"{self.player} {self.stat} over {self.line:g}: "
                f"{self.mid*100:.1f}% ({self.spread_c:.0f}c wide, "
                f"vol {self.volume:.0f})")


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def fetch_series(ticker: str, timeout: float = 30.0) -> list[KalshiQuote]:
    """Open, two-sided, tight markets for one series. Free."""
    hit = _CACHE.get(ticker)
    if hit and (time.time() - hit[0]) < CACHE_TTL:
        return hit[1]
    league, stat = SERIES.get(ticker, ("", ""))
    try:
        r = requests.get(f"{BASE}/markets",
                         params={"series_ticker": ticker, "status": "open",
                                 "limit": 1000},
                         impersonate="chrome", timeout=timeout)
    except Exception:
        return []
    if r.status_code != 200:
        return []
    out: list[KalshiQuote] = []
    for m in r.json().get("markets", []):
        ask, bid = _f(m.get("yes_ask_dollars")), _f(m.get("yes_bid_dollars"))
        if ask <= 0 or bid <= 0 or (ask - bid) > MAX_SPREAD:
            continue
        mt = re.match(r"^(.*?):\s*(\d+)\+", m.get("title") or "")
        if not mt:
            continue
        out.append(KalshiQuote(
            player=mt.group(1).strip(), league=league, stat=stat,
            # "15+ points" is P(X >= 15), which for an integer stat is
            # exactly a book's "over 14.5".
            line=int(mt.group(2)) - 0.5,
            bid=bid, ask=ask, volume=_f(m.get("volume_24h_fp")),
            close_date=str(m.get("close_time") or "")[:10]))
    _CACHE[ticker] = (time.time(), out)
    return out


def quotes_for(player: str, stat: str, league: str | None = None
               ) -> list[KalshiQuote]:
    """Every Kalshi quote for one player/stat. Free; empty when uncovered."""
    nk = name_key(player)
    st = (stat or "").lower()
    tickers = [t for t, (lg, s) in SERIES.items()
               if s.lower() == st and (league is None or lg == league.upper())]
    out = []
    for t in tickers:
        out.extend(q for q in fetch_series(t) if name_key(q.player) == nk)
    return sorted(out, key=lambda q: q.line)


def _why_empty(player: str, stat: str, league: str | None) -> str:
    """Say which of the several possible reasons actually applies."""
    covered = sorted({s for _, s in SERIES.values()})
    tickers = [t for t, (lg, s) in SERIES.items() if s.lower() == (stat or "").lower()]
    if not tickers:
        return (f"Kalshi has no player-prop series for {stat}. "
                f"It covers: {', '.join(covered)}.")

    ticker = tickers[0]
    live = fetch_series(ticker)
    if live:
        names = sorted({q.player for q in live})
        return (f"Kalshi covers {stat}, but is not quoting {player} right now "
                f"-- it has {len(names)} player(s) open on this stat "
                f"({', '.join(names[:4])}{'...' if len(names) > 4 else ''}).")

    # Nothing open at all: almost always because the games have started.
    import datetime
    today = datetime.date.today().isoformat()
    try:
        r = requests.get(f"{BASE}/markets",
                         params={"series_ticker": ticker, "status": "settled",
                                 "limit": 1000},
                         impersonate="chrome", timeout=20)
        settled_today = sum(
            1 for m in (r.json().get("markets", []) if r.status_code == 200 else [])
            if str(m.get("close_time") or "").startswith(today))
    except Exception:
        settled_today = 0

    if settled_today:
        return (f"Kalshi listed {settled_today} {stat} markets today and they "
                f"have already CLOSED -- it stops trading at first pitch. "
                f"If the game has started, there is nothing to bet either.")
    return (f"Kalshi covers {stat} but has no open market for it right now "
            f"(markets appear a few days ahead and close at game time).")


def price_pp_line(player: str, stat: str, pp_line: float,
                  league: str | None = None) -> dict:
    """What Kalshi says about a specific PrizePicks line.

    Uses the same exact-side rule as the book path: on a whole PP line, the
    quote below prices the UNDER exactly and the one above prices the OVER,
    and the gap between them is the push probability.
    """
    from batch_pickem.pushes import exact_side_prob

    qs = quotes_for(player, stat, league)
    res: dict = {"quotes": [q.__dict__ | {"mid": q.mid, "spread_c": q.spread_c,
                                          "extreme": q.extreme} for q in qs],
                 "decomposition": {}, "covered": bool(qs)}
    if not qs:
        # Three very different failures used to share one message, and the one
        # it named was usually the wrong one. Distinguish them: "no market for
        # RBIs" was reported while Kalshi had 444 RBI markets that night, all
        # closed because the games had started.
        res["why"] = _why_empty(player, stat, league)
        return res

    rung = {q.line: q.mid for q in qs if not q.extreme}
    for side in ("over", "under"):
        for bl in sorted(rung, key=lambda b: abs(b - pp_line)):
            p = exact_side_prob(pp_line, side, bl, rung[bl], stat)
            if p is not None:
                res["decomposition"][side] = {"prob": p, "from_line": bl}
                break
    lo, hi = pp_line - 0.5, pp_line + 0.5
    if float(pp_line).is_integer() and lo in rung and hi in rung:
        res["decomposition"]["push"] = {"prob": rung[lo] - rung[hi],
                                        "exact": True}
    if not res["decomposition"]:
        have = sorted(q.line for q in qs)
        live = sorted(rung)
        if not live:
            res["why"] = (f"Kalshi quotes {have} for {player}, but all of them "
                          f"are at or past 95c/5c -- effectively decided, so "
                          f"they say nothing about a line.")
        else:
            need = (f"{pp_line - 0.5:g} or {pp_line + 0.5:g}"
                    if float(pp_line).is_integer() else f"{pp_line:g}")
            res["why"] = (f"Kalshi quotes {live} for {player}; pricing the "
                          f"{pp_line:g} line needs a rung at {need}.")
    return res


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    total = 0
    print(f"{'series':<16} {'league':<6} {'stat':<18} {'tight':>6} "
          f"{'usable':>7} {'extreme':>8}")
    print("-" * 66)
    for t, (lg, st) in SERIES.items():
        qs = fetch_series(t)
        ex = sum(1 for q in qs if q.extreme)
        total += len(qs) - ex
        print(f"{t:<16} {lg:<6} {st:<18} {len(qs):6d} {len(qs)-ex:7d} {ex:8d}")
    print(f"\nusable free Kalshi prop quotes right now: {total}")
    print("(tight = two-sided and <= 4c wide; extreme = >= 95c or <= 5c, "
          "effectively decided)")
