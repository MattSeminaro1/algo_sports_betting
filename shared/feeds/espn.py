"""Player box scores for the leagues MLB's own API does not cover.

    from shared.feeds import espn
    client = espn.Espn()
    for game in client.final_games("NFL", "2026-09-21"):
        rows = espn.player_stats(client.summary("NFL", game["event_id"]), "NFL")

WHY ESPN. `shared/outcomestore.py`'s SOURCE_RANK has reserved `"espn": 1`
since before this module existed -- below `mlb_statsapi` and the other league
APIs, above `kalshi`. It is free, needs no key, and covers every league
PrizePicks posts team sports for. It ranks BELOW a league's own API on
purpose: where both have an opinion, the league's own feed is the record.

THE 403, AND WHY curl_cffi. A plain urllib request to site.api.espn.com is
refused outright. `curl_cffi` with `impersonate="chrome"` is accepted, and it
is already a dependency -- batch_pickem/lineups.py reaches MLB's feed the same
way.

LABELS, NOT POSITIONS. A box score category arrives as parallel arrays:
`labels` names the columns and each athlete's `stats` holds the values in that
order. Reading by INDEX would be silently wrong the first time ESPN inserts a
column -- and it does, per sport and per season. Every extractor here looks up
its label by name and returns None when the label is absent, so a changed
payload loses one stat rather than shifting every stat by one.

WHAT IT DELIBERATELY DOES NOT MAP. `fantasy score` (a league-specific scoring
formula this repo does not model), `double-double` and `quarters with 3+
points` (derived from play-by-play, not from a box score line). An unmapped
stat records nothing, which grades nothing -- far better than recording a
number that is confidently wrong.
"""

from __future__ import annotations

from typing import Any, Callable

BASE = "https://site.api.espn.com/apis/site/v2/sports"

# Board league -> ESPN's sport/league path. MLB is absent on purpose: it has a
# better source, and a second writer of the same rows is how the archive ends
# up disagreeing with itself.
SPORT_PATHS: dict[str, str] = {
    "NFL": "football/nfl",
    "CFB": "football/college-football",
    "NBA": "basketball/nba",
    "WNBA": "basketball/wnba",
    "NHL": "hockey/nhl",
}


def _num(text: Any) -> float | None:
    """A box-score cell as a number. '--', '' and 'N/A' are absent, not zero."""
    if text is None:
        return None
    s = str(text).strip().replace("+", "")
    if s in ("", "--", "-", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _pair(text: Any, index: int) -> float | None:
    """One side of a 'made-attempted' cell: '3-6', '11/27'."""
    if text is None:
        return None
    s = str(text).strip()
    for sep in ("-", "/"):
        if sep in s:
            parts = s.split(sep)
            if len(parts) == 2:
                return _num(parts[index])
    return None


# Each entry: board stat_key -> (ESPN category, label, how to read the cell).
#
# The board's own vocabulary is the target -- 'receiving yards', not
# 'receivingYards' -- because `outcomes.stat_key` is joined directly against
# `board.stat_key` and a near-miss silently grades nothing.
Extractor = Callable[[Any], "float | None"]

_FOOTBALL: dict[str, tuple[str, str, Extractor]] = {
    "pass yards": ("passing", "YDS", _num),
    "pass tds": ("passing", "TD", _num),
    "int": ("passing", "INT", _num),
    "pass completions": ("passing", "C/ATT", lambda v: _pair(v, 0)),
    "pass attempts": ("passing", "C/ATT", lambda v: _pair(v, 1)),
    "rush yards": ("rushing", "YDS", _num),
    "rush attempts": ("rushing", "CAR", _num),
    "rush tds": ("rushing", "TD", _num),
    "longest rush": ("rushing", "LONG", _num),
    "receiving yards": ("receiving", "YDS", _num),
    "receptions": ("receiving", "REC", _num),
    "rec tds": ("receiving", "TD", _num),
    "longest reception": ("receiving", "LONG", _num),
    "targets": ("receiving", "TGTS", _num),
    "kicking points": ("kicking", "PTS", _num),
    "fg made": ("kicking", "FG", lambda v: _pair(v, 0)),
}

_BASKETBALL: dict[str, tuple[str, str, Extractor]] = {
    "points": ("", "PTS", _num),
    "rebounds": ("", "REB", _num),
    "assists": ("", "AST", _num),
    "blocked shots": ("", "BLK", _num),
    "steals": ("", "STL", _num),
    "turnovers": ("", "TO", _num),
    "offensive rebounds": ("", "OREB", _num),
    "defensive rebounds": ("", "DREB", _num),
    "3-pt made": ("", "3PT", lambda v: _pair(v, 0)),
    "3-pt attempted": ("", "3PT", lambda v: _pair(v, 1)),
    "fg made": ("", "FG", lambda v: _pair(v, 0)),
    "fg attempted": ("", "FG", lambda v: _pair(v, 1)),
    "free throws made": ("", "FT", lambda v: _pair(v, 0)),
    "personal fouls": ("", "PF", _num),
}

_HOCKEY: dict[str, tuple[str, str, Extractor]] = {
    "goals": ("", "G", _num),
    "assists": ("", "A", _num),
    # "S", NOT "SOG". ESPN's NHL box carries both columns and SOG is 0 for
    # every skater; S is shots on goal, and per team it sums exactly to the
    # box score's own team `shotsTotal` (8 of 8 teams checked, 2026-10-13
    # games). Reading SOG stored 5,544 zeros from 2026-09-19 to 2026-10-13
    # and graded all 6,104 NHL shots-on-goal legs as unders.
    "shots on goal": ("", "S", _num),
    "blocked shots": ("", "BS", _num),
    "plus/minus": ("", "+/-", _num),
    "goalie saves": ("", "SV", _num),
    "goals allowed": ("", "GA", _num),
}

_BY_LEAGUE = {
    "NFL": _FOOTBALL, "CFB": _FOOTBALL,
    "NBA": _BASKETBALL, "WNBA": _BASKETBALL,
    "NHL": _HOCKEY,
}

# Stats the board offers as a SUM of others. Computed only when every part is
# present -- a missing part means the total is unknown, not smaller.
_COMBOS: dict[str, tuple[str, ...]] = {
    "pts+rebs+asts": ("points", "rebounds", "assists"),
    "pts+rebs": ("points", "rebounds"),
    "pts+asts": ("points", "assists"),
    "rebs+asts": ("rebounds", "assists"),
    "pass+rush yds": ("pass yards", "rush yards"),
    "rush+rec yds": ("rush yards", "receiving yards"),
    # NHL scoring "points" are goals plus assists. Basketball's `points` is a
    # real box-score column and is mapped directly above, so this is applied
    # only where `points` was not already read.
    "points": ("goals", "assists"),
    # A touchdown SCORED -- rushing or receiving. Passing tds are thrown, not
    # scored, and including them would credit a quarterback with an anytime TD
    # for every throw.
    "anytime tds": ("rush tds", "rec tds"),
}


def combine(stats: dict[str, float]) -> dict[str, float]:
    """Add the derived totals the board prices but a box score does not carry."""
    out = dict(stats)
    for key, parts in _COMBOS.items():
        if key in out:
            continue
        have = [out.get(p) for p in parts]
        if all(v is not None for v in have):
            out[key] = float(sum(have))
    return out


def player_stats(summary: dict, league: str) -> list[dict]:
    """[{player, team, stats: {stat_key: value}}] from one game summary.

    Returns [] rather than raising for a game with no box score -- postponed,
    in progress, or simply not carried.
    """
    table = _BY_LEAGUE.get((league or "").upper())
    if not table:
        return []

    out: list[dict] = []
    for team_block in (summary.get("boxscore") or {}).get("players") or []:
        team = (team_block.get("team") or {}).get("displayName")
        abbr = (team_block.get("team") or {}).get("abbreviation")
        by_player: dict[str, dict] = {}

        for cat in team_block.get("statistics") or []:
            cat_name = (cat.get("name") or "").strip()
            labels = cat.get("labels") or []
            index = {label: i for i, label in enumerate(labels)}

            for athlete in cat.get("athletes") or []:
                person = athlete.get("athlete") or {}
                name = person.get("displayName")
                if not name:
                    continue
                cells = athlete.get("stats") or []
                entry = by_player.setdefault(
                    name, {"player": name, "team": team, "team_abbr": abbr,
                           "espn_id": person.get("id"), "stats": {}})

                for stat_key, (want_cat, label, read) in table.items():
                    # An empty want_cat means "any category" -- basketball and
                    # hockey put every column in one unnamed block, football
                    # splits them by category and the names matter.
                    if want_cat and want_cat != cat_name:
                        continue
                    i = index.get(label)
                    if i is None or i >= len(cells):
                        continue
                    v = read(cells[i])
                    if v is not None:
                        entry["stats"].setdefault(stat_key, v)

        for entry in by_player.values():
            entry["stats"] = combine(entry["stats"])
            if entry["stats"]:
                out.append(entry)
    return out


class Espn:
    """Scoreboard and box scores. No key, no quota, but not ours -- be polite."""

    def __init__(self, session=None, timeout: int = 25) -> None:
        self._session = session
        self.timeout = timeout

    @property
    def session(self):
        if self._session is None:
            from curl_cffi import requests

            self._session = requests.Session(impersonate="chrome")
        return self._session

    def _get(self, path: str, **params) -> dict:
        r = self.session.get(f"{BASE}/{path}", params=params,
                             timeout=self.timeout)
        if r.status_code != 200:
            raise RuntimeError(f"ESPN {path} -> HTTP {r.status_code}")
        return r.json()

    def scoreboard(self, league: str, date: str) -> dict:
        """One day's games. `date` is YYYY-MM-DD."""
        path = SPORT_PATHS[(league or "").upper()]
        return self._get(f"{path}/scoreboard", dates=date.replace("-", ""))

    def summary(self, league: str, event_id: str) -> dict:
        path = SPORT_PATHS[(league or "").upper()]
        return self._get(f"{path}/summary", event=event_id)

    def final_games(self, league: str, date: str) -> list[dict]:
        """Games on `date` that have FINISHED, with what it takes to link one.

        Only finals: a box score read mid-game is a partial total that would
        grade a prop against an unfinished number, and `outcomes` has no way
        to say "so far".
        """
        out = []
        for ev in self.scoreboard(league, date).get("events") or []:
            comp = (ev.get("competitions") or [{}])[0]
            state = (((ev.get("status") or {}).get("type") or {})
                     .get("state"))
            if state != "post":
                continue
            teams = {}
            for c in comp.get("competitors") or []:
                side = c.get("homeAway")
                t = c.get("team") or {}
                if side:
                    teams[side] = {"name": t.get("displayName"),
                                   "abbr": t.get("abbreviation")}
            if "home" not in teams or "away" not in teams:
                continue
            out.append({"event_id": str(ev.get("id")),
                        "commence_time": ev.get("date"),
                        "home": teams["home"], "away": teams["away"]})
        return out
