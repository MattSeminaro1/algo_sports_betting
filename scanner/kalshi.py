"""Kalshi public market-data client (no auth needed for reading prices).

Kalshi is a CFTC-regulated prediction-market exchange; PrizePicks' "Team Picks"
are powered by it. Each market is a YES/NO contract settling at $1/$0, so the
price (in dollars, 0.01-0.99) is a directly comparable probability. We only
read public prices -- no account, no orders.
"""

from __future__ import annotations

from dataclasses import dataclass

from curl_cffi import requests

BASE = "https://api.elections.kalshi.com/trade-api/v2"


@dataclass
class KalshiMarket:
    ticker: str
    event_ticker: str
    title: str          # e.g. "Colorado vs San Francisco Winner?"
    team: str           # yes_sub_title, e.g. "San Francisco"
    yes_bid: float
    yes_ask: float
    no_bid: float
    no_ask: float
    last: float
    volume_24h: float
    liquidity: float
    close_time: str     # ISO; the game time -- used to match the right date

    @property
    def date(self) -> str:
        """UTC date (YYYY-MM-DD) the contract settles / game is played."""
        return self.close_time[:10] if self.close_time else ""

    @property
    def mid(self) -> float | None:
        """Mid price = fair-ish market probability, if both sides quoted."""
        if self.yes_bid and self.yes_ask:
            return (self.yes_bid + self.yes_ask) / 2
        return None

    @property
    def spread(self) -> float | None:
        if self.yes_bid and self.yes_ask:
            return self.yes_ask - self.yes_bid
        return None


def _f(v) -> float:
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def fetch_series_markets(series_ticker: str, status: str = "open") -> list[KalshiMarket]:
    """All markets for a series (paginated via cursor)."""
    out: list[KalshiMarket] = []
    cursor = None
    for _ in range(20):  # safety cap
        params = {"series_ticker": series_ticker, "status": status, "limit": 200}
        if cursor:
            params["cursor"] = cursor
        r = requests.get(f"{BASE}/markets", params=params, impersonate="chrome", timeout=25)
        if r.status_code != 200:
            raise RuntimeError(f"Kalshi {r.status_code}: {r.text[:150]}")
        data = r.json()
        for m in data.get("markets", []):
            out.append(KalshiMarket(
                ticker=m.get("ticker", ""),
                event_ticker=m.get("event_ticker", ""),
                title=m.get("title", ""),
                team=m.get("yes_sub_title", "") or "",
                yes_bid=_f(m.get("yes_bid_dollars")),
                yes_ask=_f(m.get("yes_ask_dollars")),
                no_bid=_f(m.get("no_bid_dollars")),
                no_ask=_f(m.get("no_ask_dollars")),
                last=_f(m.get("last_price_dollars")),
                volume_24h=_f(m.get("volume_24h_fp")),
                liquidity=_f(m.get("liquidity_dollars")),
                close_time=m.get("close_time", "") or "",
            ))
        cursor = data.get("cursor")
        if not cursor:
            break
    return out


# Common sports series tickers on Kalshi.
SERIES = {
    "mlb_game": "KXMLBGAME",
}


if __name__ == "__main__":
    ms = fetch_series_markets(SERIES["mlb_game"])
    print(f"KXMLBGAME open markets: {len(ms)}")
    for m in ms[:8]:
        sp = f"{m.spread:.2f}" if m.spread is not None else "n/a"
        print(f"  {m.team:<18} yes_ask={m.yes_ask:.2f} yes_bid={m.yes_bid:.2f} "
              f"mid={m.mid} spread={sp} vol24h={m.volume_24h:.0f}")
