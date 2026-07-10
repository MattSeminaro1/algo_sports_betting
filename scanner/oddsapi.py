"""The Odds API v4 client (player props are per-event).

Flow:
  1. GET /v4/sports/{sport}/events         -> upcoming games (cheap: 0 quota)
  2. GET /v4/sports/{sport}/events/{id}/odds?markets=...  -> props per game

Each event-odds request costs quota = (#markets) x (#regions). We fetch all
MLB prop markets in one request per event to keep the count predictable, and
surface the remaining quota from response headers so usage is visible.

Docs: https://the-odds-api.com/liveapi/guides/v4/
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from curl_cffi import requests

from scanner.config import require_odds_api_key

BASE = "https://api.the-odds-api.com/v4"


@dataclass
class QuotaInfo:
    remaining: str | None = None
    used: str | None = None
    last: str | None = None


@dataclass
class OddsClient:
    api_key: str = field(default_factory=require_odds_api_key)
    region: str = "us"
    odds_format: str = "american"
    quota: QuotaInfo = field(default_factory=QuotaInfo)

    def _get(self, path: str, params: dict[str, Any]) -> Any:
        import time

        params = {**params, "apiKey": self.api_key}
        last_exc = None
        for attempt in range(3):
            try:
                r = requests.get(f"{BASE}{path}", params=params, timeout=30)
                break
            except Exception as e:  # transient connection reset / TLS blip
                last_exc = e
                time.sleep(1.5 * (attempt + 1))
        else:
            raise RuntimeError(f"Odds API unreachable for {path}: {last_exc}")
        # Quota headers are returned on every call.
        h = r.headers
        self.quota = QuotaInfo(
            remaining=h.get("x-requests-remaining"),
            used=h.get("x-requests-used"),
            last=h.get("x-requests-last"),
        )
        if r.status_code != 200:
            raise RuntimeError(
                f"Odds API {r.status_code} for {path}: {r.text[:200]}"
            )
        return r.json()

    def list_events(self, sport_key: str = "baseball_mlb") -> list[dict]:
        """Upcoming/live events. This endpoint does not consume quota."""
        return self._get(f"/sports/{sport_key}/events", {})

    def quota_remaining(self) -> int | None:
        """Current remaining quota via a zero-cost call."""
        self._get("/sports", {})
        try:
            return int(float(self.quota.remaining))
        except (TypeError, ValueError):
            return None

    def event_player_props(
        self,
        event_id: str,
        markets: list[str],
        sport_key: str = "baseball_mlb",
    ) -> dict:
        """Player props for one event across all books in the region."""
        return self._get(
            f"/sports/{sport_key}/events/{event_id}/odds",
            {
                "regions": self.region,
                "markets": ",".join(markets),
                "oddsFormat": self.odds_format,
            },
        )


if __name__ == "__main__":
    # Zero-quota check: confirms the key works and prints remaining quota.
    import sys

    try:
        c = OddsClient()
        events = c.list_events()
        print(f"Key OK. MLB events available now: {len(events)}")
        print(f"Quota remaining this month: {c.quota.remaining}")
        for e in events[:5]:
            print(f"  {e.get('commence_time')}  {e.get('away_team')} @ {e.get('home_team')}")
    except RuntimeError as e:
        print(f"\n{e}", file=sys.stderr)
        sys.exit(1)
