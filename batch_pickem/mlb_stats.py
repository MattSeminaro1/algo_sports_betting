"""Free MLB Stats API client: player directory + per-game stat series.

statsapi.mlb.com is MLB's official feed -- free, no key. We use it to turn a
PrizePicks (player, stat) into a game-by-game series of that stat's value,
which the distribution model then converts into P(over/under a line). This is
what lets us price demon/goblin lines (and PrizePicks-only stats like Pitches
Thrown) that no sportsbook quotes.

Responses are cached to data/mlb_cache/ so repeated runs don't refetch.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from curl_cffi import requests

from shared.names import name_key

BASE = "https://statsapi.mlb.com/api/v1"
ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "data" / "mlb_cache"
DIRECTORY_TTL = 24 * 3600      # refresh player directory daily
GAMELOG_TTL = 3 * 3600        # refresh game logs every few hours
SCHEDULE_TTL = 900            # a day's schedule moves until every game is final
FINAL_TTL = 365 * 24 * 3600   # a FINAL box score is immutable; never refetch

# PrizePicks stat -> (stat group, extractor from a game-log stat dict).
# Extractors return a numeric per-game value (or None if unavailable).
def _get(field: str) -> Callable[[dict], float | None]:
    def f(s: dict) -> float | None:
        v = s.get(field)
        return float(v) if v is not None else None
    return f


def _singles(s: dict) -> float | None:
    h, d, t, hr = s.get("hits"), s.get("doubles"), s.get("triples"), s.get("homeRuns")
    if None in (h, d, t, hr):
        return None
    return float(h - d - t - hr)


def _hrr(s: dict) -> float | None:
    h, r, rbi = s.get("hits"), s.get("runs"), s.get("rbi")
    if None in (h, r, rbi):
        return None
    return float(h + r + rbi)


STAT_EXTRACTORS: dict[str, tuple[str, Callable[[dict], float | None]]] = {
    # hitting
    "total bases": ("hitting", _get("totalBases")),
    "hits": ("hitting", _get("hits")),
    "home runs": ("hitting", _get("homeRuns")),
    "rbis": ("hitting", _get("rbi")),
    "runs": ("hitting", _get("runs")),
    "runs scored": ("hitting", _get("runs")),
    "doubles": ("hitting", _get("doubles")),
    "triples": ("hitting", _get("triples")),
    "stolen bases": ("hitting", _get("stolenBases")),
    "walks": ("hitting", _get("baseOnBalls")),
    "hitter strikeouts": ("hitting", _get("strikeOuts")),
    "singles": ("hitting", _singles),
    "hits+runs+rbis": ("hitting", _hrr),
    "hits+runs+rbi": ("hitting", _hrr),
    # pitching
    "pitcher strikeouts": ("pitching", _get("strikeOuts")),
    "strikeouts": ("pitching", _get("strikeOuts")),
    "hits allowed": ("pitching", _get("hits")),
    "walks allowed": ("pitching", _get("baseOnBalls")),
    "earned runs allowed": ("pitching", _get("earnedRuns")),
    "pitching outs": ("pitching", _get("outs")),
    "pitches thrown": ("pitching", _get("numberOfPitches")),
}


def stat_group(pp_stat: str) -> str | None:
    entry = STAT_EXTRACTORS.get(pp_stat.strip().lower())
    return entry[0] if entry else None


class MLBStats:
    def __init__(self, season: int = 2026):
        self.season = season
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self._dir_by_key: dict[str, dict] | None = None

    # ---- caching helpers ----
    def _cache_path(self, name: str) -> Path:
        return CACHE_DIR / name

    def _cached_get(self, cache_name: str, ttl: float, url: str, params: dict) -> dict:
        p = self._cache_path(cache_name)
        if p.exists() and (time.time() - p.stat().st_mtime) < ttl:
            return json.loads(p.read_text(encoding="utf-8"))
        # retry transient network failures (statsapi.mlb.com occasionally
        # times out); fall back to a STALE cache file rather than crash the
        # whole daily job if the API is unreachable.
        last = None
        for attempt in range(3):
            try:
                r = requests.get(url, params=params, timeout=30)
                if r.status_code != 200:
                    raise RuntimeError(f"MLB API {r.status_code} for {url}")
                data = r.json()
                p.write_text(json.dumps(data), encoding="utf-8")
                return data
            except Exception as e:
                last = e
                time.sleep(1.5 * (attempt + 1))
        if p.exists():  # better a stale log than a crash
            return json.loads(p.read_text(encoding="utf-8"))
        raise RuntimeError(f"MLB API unreachable for {url}: {last}")

    # ---- directory ----
    def directory(self) -> dict[str, dict]:
        """name_key -> player record ({id, fullName, position, group})."""
        if self._dir_by_key is not None:
            return self._dir_by_key
        data = self._cached_get(
            f"players_{self.season}.json", DIRECTORY_TTL,
            f"{BASE}/sports/1/players", {"season": self.season},
        )
        by_key: dict[str, dict] = {}
        for p in data.get("people", []):
            pos = p.get("primaryPosition", {}).get("abbreviation", "")
            by_key[name_key(p.get("fullName", ""))] = {
                "id": p.get("id"),
                "fullName": p.get("fullName"),
                "position": pos,
                "is_pitcher": pos == "P",
                "team_id": p.get("currentTeam", {}).get("id"),
            }
        self._dir_by_key = by_key
        return by_key

    def find_player(self, name: str) -> dict | None:
        return self.directory().get(name_key(name))

    # ---- schedule + box scores ----
    #
    # The game-log endpoints above answer "how has this player done all
    # season", which is what pricing needs. Settlement asks the opposite
    # question -- "what happened in THIS game, to everyone" -- and a box score
    # answers it for a whole roster in one call. A slate is ~15 games against
    # ~300 players on the board, so this is 20x fewer requests.
    def schedule(self, date: str) -> list[dict]:
        """Games on one YYYY-MM-DD, with gamePk, teams and status."""
        data = self._cached_get(
            f"schedule_{date}.json", SCHEDULE_TTL, f"{BASE}/schedule",
            {"sportId": 1, "date": date},
        )
        out = []
        for d in data.get("dates", []):
            out.extend(d.get("games", []))
        return out

    def boxscore(self, game_pk: int) -> dict:
        """Final box score for one game. Cached for a year -- it cannot change.

        Only call this for a game the schedule reports as Final. A live game
        returns a PARTIAL box score with the same shape, and storing that as a
        settled value is silently wrong in the worst way: a 1-for-2 line looks
        exactly like a finished 1-for-2.
        """
        return self._cached_get(
            f"boxscore_{game_pk}.json", FINAL_TTL,
            f"{BASE.replace('/v1', '/v1')}/game/{game_pk}/boxscore", {},
        )

    # ---- game logs ----
    def game_log(self, player_id: int, group: str) -> list[dict]:
        """List of per-game stat dicts (most recent last) for hitting/pitching."""
        return [s for _, s in self.game_log_dated(player_id, group)]

    def game_log_dated(self, player_id: int, group: str) -> list[tuple[str, dict]]:
        """Per-game (date, stat dict) pairs -- date is needed to align two
        players' games when measuring same-game correlation."""
        data = self._cached_get(
            f"gamelog_{player_id}_{group}_{self.season}.json", GAMELOG_TTL,
            f"{BASE}/people/{player_id}/stats",
            {"stats": "gameLog", "group": group, "season": self.season},
        )
        stats = data.get("stats", [])
        if not stats:
            return []
        return [(sp.get("date", ""), sp.get("stat", {}))
                for sp in stats[0].get("splits", [])]

    def gamepk_stat_series(self, name: str, pp_stat: str) -> dict[int, float] | None:
        """gamePk -> stat value. Same gamePk across two players = same physical
        game, which is what same-game correlation must be measured on."""
        entry = STAT_EXTRACTORS.get(pp_stat.strip().lower())
        if not entry:
            return None
        group, extract = entry
        player = self.find_player(name)
        if not player:
            return None
        data = self._cached_get(
            f"gamelog_{player['id']}_{group}_{self.season}.json", GAMELOG_TTL,
            f"{BASE}/people/{player['id']}/stats",
            {"stats": "gameLog", "group": group, "season": self.season},
        )
        stats = data.get("stats", [])
        if not stats:
            return None
        out: dict[int, float] = {}
        for sp in stats[0].get("splits", []):
            gpk = sp.get("game", {}).get("gamePk")
            v = extract(sp.get("stat", {}))
            if gpk is not None and v is not None:
                out[int(gpk)] = float(v)
        return out

    def dated_stat_series(self, name: str, pp_stat: str) -> list[tuple[str, float]] | None:
        """(date, value) per game for a PrizePicks stat, for correlation work."""
        entry = STAT_EXTRACTORS.get(pp_stat.strip().lower())
        if not entry:
            return None
        group, extract = entry
        player = self.find_player(name)
        if not player:
            return None
        out = []
        for date, g in self.game_log_dated(player["id"], group):
            v = extract(g)
            if v is not None and date:
                out.append((date, float(v)))
        return out

    def stat_series(self, name: str, pp_stat: str) -> list[float] | None:
        """Game-by-game values of a PrizePicks stat for a named player.

        Returns None if the player or stat can't be resolved.
        """
        entry = STAT_EXTRACTORS.get(pp_stat.strip().lower())
        if not entry:
            return None
        group, extract = entry
        player = self.find_player(name)
        if not player:
            return None
        games = self.game_log(player["id"], group)
        series = [extract(g) for g in games]
        return [v for v in series if v is not None]

    def stat_and_opportunity(self, name: str, pp_stat: str) -> tuple[list[float], list[float]] | None:
        """Per-game (stat value, opportunity) pairs where both are present.

        "Opportunity" is plate appearances for hitters and batters faced for
        pitchers -- the denominator for a per-opportunity rate that a
        playing-time adjustment scales by expected opportunities today.
        """
        entry = STAT_EXTRACTORS.get(pp_stat.strip().lower())
        if not entry:
            return None
        group, extract = entry
        player = self.find_player(name)
        if not player:
            return None
        opp_field = "plateAppearances" if group == "hitting" else "battersFaced"
        stats, opps = [], []
        for g in self.game_log(player["id"], group):
            v = extract(g)
            o = g.get(opp_field)
            if v is not None and o is not None:
                stats.append(float(v))
                opps.append(float(o))
        return stats, opps


if __name__ == "__main__":
    api = MLBStats()
    d = api.directory()
    print(f"directory: {len(d)} players")
    for name, stat in [("Aaron Judge", "Total Bases"), ("Aaron Judge", "Hits"),
                       ("Shohei Ohtani", "Home Runs")]:
        s = api.stat_series(name, stat)
        if s:
            print(f"{name} {stat}: {len(s)} games, mean={sum(s)/len(s):.2f}, "
                  f"max={max(s):.0f}, series[-10:]={s[-10:]}")
        else:
            print(f"{name} {stat}: not found")
