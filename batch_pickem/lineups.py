"""Today's confirmed lineups + probable pitchers from the free MLB feed.

This is the conditioning information the raw distribution model lacks: whether a
player is actually starting, and (for hitters) their batting-order slot, which
sets expected plate appearances. Players not in a posted lineup / not a probable
pitcher are treated as unconfirmed and skipped by the pricer -- we don't bet a
guy who might be benched.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from curl_cffi import requests

from shared.names import name_key

BASE = "https://statsapi.mlb.com/api/v1"

# League-average plate appearances per game by batting-order slot (1-9),
# for a standard 9-inning game. Source: standard sabermetric PA/slot values.
EXPECTED_PA_BY_SLOT = {
    1: 4.65, 2: 4.55, 3: 4.44, 4: 4.34, 5: 4.23,
    6: 4.13, 7: 4.02, 8: 3.92, 9: 3.81,
}


@dataclass
class StarterInfo:
    slot: int          # 1-9 batting order position
    team: str
    expected_pa: float


@dataclass
class Lineups:
    date: str
    hitters: dict[str, StarterInfo]   # name_key -> StarterInfo
    probable_pitchers: dict[str, str]  # name_key -> team
    matchups: list[tuple[str, str]]    # (away_abbr, home_abbr), not-yet-final

    def hitter(self, name: str) -> StarterInfo | None:
        return self.hitters.get(name_key(name))

    def is_probable_pitcher(self, name: str) -> bool:
        return name_key(name) in self.probable_pitchers

    def opponent_of(self, team: str) -> str | None:
        for a, h in self.matchups:
            if team == a:
                return h
            if team == h:
                return a
        return None


# A dropped connection is retried, not fatal. 2026-10-20 17:00: one
# "curl: (35) Recv failure: Connection was reset" from statsapi.mlb.com killed
# the whole daily report at section 2, after the match had already been paid
# for. The same call succeeded minutes later.
ATTEMPTS = 3
BACKOFF_S = 2.0


def _get_schedule(params: dict):
    import time

    for attempt in range(1, ATTEMPTS + 1):
        try:
            return requests.get(f"{BASE}/schedule", params=params, timeout=30)
        except requests.RequestsError:
            if attempt == ATTEMPTS:
                raise
            time.sleep(BACKOFF_S * attempt)


def fetch_lineups(date: str | None = None) -> Lineups:
    date = date or datetime.date.today().isoformat()
    r = _get_schedule(
        {"sportId": 1, "date": date, "hydrate": "probablePitcher,lineups,team"})
    if r.status_code != 200:
        raise RuntimeError(f"MLB schedule {r.status_code}")
    data = r.json()

    hitters: dict[str, StarterInfo] = {}
    probables: dict[str, str] = {}
    matchups: list[tuple[str, str]] = []
    dates = data.get("dates", [])
    games = dates[0].get("games", []) if dates else []
    for g in games:
        if g.get("status", {}).get("detailedState") not in ("Final", "Game Over", "Completed Early"):
            aab = g.get("teams", {}).get("away", {}).get("team", {}).get("abbreviation", "")
            hab = g.get("teams", {}).get("home", {}).get("team", {}).get("abbreviation", "")
            if aab and hab:
                matchups.append((aab, hab))
        lineups = g.get("lineups", {})
        teams = g.get("teams", {})
        for side, key in (("away", "awayPlayers"), ("home", "homePlayers")):
            team_name = teams.get(side, {}).get("team", {}).get("abbreviation") \
                or teams.get(side, {}).get("team", {}).get("name", "")
            players = lineups.get(key, [])
            # players are in batting order: index 0 = slot 1
            for i, p in enumerate(players[:9], start=1):
                nk = name_key(p.get("fullName", ""))
                if nk:
                    hitters[nk] = StarterInfo(
                        slot=i, team=team_name,
                        expected_pa=EXPECTED_PA_BY_SLOT.get(i, 4.0),
                    )
            pp = teams.get(side, {}).get("probablePitcher", {})
            if pp.get("fullName"):
                probables[name_key(pp["fullName"])] = team_name

    return Lineups(date=date, hitters=hitters, probable_pitchers=probables,
                   matchups=matchups)


if __name__ == "__main__":
    lu = fetch_lineups("2026-07-07")
    print(f"date {lu.date}: {len(lu.hitters)} confirmed hitters, "
          f"{len(lu.probable_pitchers)} probable pitchers")
    for name in ["Riley Greene", "Gunnar Henderson", "Nick Kurtz"]:
        h = lu.hitter(name)
        print(f"  {name}: slot {h.slot} ({h.team}), exp PA {h.expected_pa}" if h else f"  {name}: not starting")
    print("  probables sample:", list(lu.probable_pitchers)[:5])
