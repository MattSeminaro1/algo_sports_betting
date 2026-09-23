"""Create the games dimension from the league's own schedule.

    python -m run.sync_games                 # every league
    python -m run.sync_games --days 7        # MLB window only
    python -m run.sync_games --date 2026-09-04
    python -m run.sync_games --league NFL

TWO SOURCES, BECAUSE MLB HAS A BETTER ONE
-----------------------------------------
MLB comes from the MLB Stats API: it carries gamePk, a real status, and it is
already the source of `outcomes`, so its game_ids MUST be the ones the box
scores resolve to. Nothing else may create an MLB game.

Every other league comes from ParlayAPI's `/events` and `/scores`, which give
home_team, away_team, commence_time, a stable event id and a `completed` flag.
Both cost 0 credits, so covering every configured league is free -- a full
sweep of all seven moved the monthly counter by less than 400 of 1,000,000.

WHY THIS WAS WORTH DOING, given ParlayAPI cannot grade anything.
`/scores` returns TEAM scores, not player box scores, so it cannot settle a
player prop -- `outcomes` is still MLB-only and so, therefore, is `result`.
What the games dimension buys is LINKAGE: before this, 100% of NFL, WNBA, CFB,
NBA and NHL board rows carried no game_id at all, which is why
BoardLive.Recommendations.Correlations refuses to apply an opponent lift
outside MLB ("board rows carry game_id for MLB only"), why two props on one
player in a doubleheader could not be told apart outside MLB, and why nothing
non-MLB could ever be graded even once an outcome feed exists.

A LEAGUE THAT WILL NOT MATCH STAYS UNLINKED, NEVER DUPLICATED.
ParlayAPI names CFB teams inconsistently -- "CCAR" on one event, a full name on
another -- so some board rows will not find their game. That is the safe
failure: `identity.link_game` links or returns None and never creates, so the
cost is a missing game_id rather than two ids for one game. See
run/merge_teams.py for what the other outcome costs.

WHY GAMES COME FROM HERE AND NOT FROM THE BOARD
-----------------------------------------------
A PrizePicks board row names the player's team and, in `description`, the
opponent. It says nothing about venue -- "TB" against "NYM" reads identically
whoever is hosting. A game created from that would have a 50/50 orientation,
and the wrong half become duplicates the moment the real schedule arrives with
home and away the other way round. Two ids for one game is the exact failure
shared/identity.py exists to prevent, and it would be invisible: both ids look
perfectly reasonable.

So the schedule is the only thing allowed to CREATE a game, because it is the
only source that knows which team is home. Everything else links
(identity.link_game).

Run this BEFORE the board scrape: a board row scraped ahead of its game
existing simply carries no game_id, and stays unlinked until the next scrape.
"""

from __future__ import annotations

import argparse
import datetime
import sys

from batch_pickem.mlb_stats import MLBStats
from shared import identity

SOURCE = "mlb_statsapi"
LEAGUE = "MLB"

# ParlayAPI supplies every league MLB's own API does not.
PARLAY_SOURCE = "parlayapi"


def sync_date(date: str, api: MLBStats | None = None,
              verbose: bool = True) -> dict:
    """Create/refresh every MLB game on one date. Safe to re-run."""
    api = api or MLBStats()
    res = {"date": date, "games": 0, "skipped": 0}
    for g in api.schedule(date):
        pk = g.get("gamePk")
        if pk is None:
            continue
        t = g.get("teams") or {}
        home = ((t.get("home") or {}).get("team") or {}).get("name")
        away = ((t.get("away") or {}).get("team") or {}).get("name")
        state = (g.get("status") or {}).get("abstractGameState")
        gid = identity.resolve_game(
            SOURCE, str(pk), LEAGUE, g.get("gameDate") or date, home, away,
            status="final" if state == "Final" else "scheduled")
        if gid is None:
            res["skipped"] += 1
            if verbose:
                print(f"  {pk} skipped: could not identify ({away} @ {home})",
                      file=sys.stderr)
            continue
        res["games"] += 1
        if verbose:
            print(f"  {gid:<52s} {state}")
    return res


# BOARD LEAGUE -> THE SPORT KEYS THAT CARRY ITS SCHEDULE.
#
# SEPARATE FROM batch_pickem.league_markets.LEAGUES ON PURPOSE. That map is
# about PROP MARKETS -- which stat names a league's books use, and what a
# /props sweep costs. This one is about fixtures, `/events` and `/scores` are
# free, and the two questions have different answers: PrizePicks posts tennis,
# esports and UFC props that no book prices for us, and those rows still need
# to know which match they belong to. Tying schedule coverage to prop coverage
# is why every non-MLB row on the board carried no game_id.
#
# A LIST, because one board league is several competitions. PrizePicks files
# MLS, NWSL and international fixtures all under "SOCCER", so a single key
# could never cover it. Each key is one free call, so breadth is cheap.
#
# Individual sports work unchanged: a tennis "game" is two players, and the
# board names the player in `player_team` and the opponent in `description`
# exactly as a team sport does.
SCHEDULE_SPORTS: dict[str, list[str]] = {
    "NFL": ["americanfootball_nfl"],
    "CFB": ["americanfootball_ncaaf"],
    "NBA": ["basketball_nba"],
    "WNBA": ["basketball_wnba"],
    "NHL": ["icehockey_nhl"],
    "TENNIS": ["tennis"],
    "SOCCER": [
        "soccer_usa_mls", "soccer_epl", "soccer_spain_la_liga",
        "soccer_germany_bundesliga", "soccer_italy_serie_a",
        "soccer_france_ligue_one", "soccer_uefa_champs_league",
        "soccer_uefa_nations_league_a", "soccer_uefa_nations_league_b",
        "soccer_uefa_nations_league_c", "soccer_uefa_nations_league_d",
        "soccer_concacaf_nations_league_c",
    ],
    "WORLD CUP": ["soccer_fifa_world_cup"],
    "CS2": ["esports_csgo"],
    "VAL": ["esports_valorant"],
    "Dota2": ["esports_dota_2"],
    "LoL": ["esports_lol"],
    "R6": ["esports_rainbow_six_siege"],
    "UFC": ["mma_ufc"],
    "BOXING": ["boxing_boxing"],
    "AFL": ["aussierules_afl"],
    "KBO": ["baseball_kbo"],
    "NPB": ["baseball_npb"],
}


def parlay_leagues() -> dict[str, list[str]]:
    """{league: [sport_key, ...]} for every league except MLB.

    MLB is excluded deliberately -- its game_ids are what `outcomes` resolves
    to, and a second creator is how one game ends up with two ids.
    """
    return {lg: keys for lg, keys in SCHEDULE_SPORTS.items()
            if lg.upper() != LEAGUE}


def sync_parlay_league(league: str, sport_key: str | list[str], client=None,
                       verbose: bool = True) -> dict:
    """Create/refresh every game for one non-MLB league. Safe to re-run.

    EVENTS AND SCORES ARE UNIONED, not chosen between: `/events` lists what is
    still to come and `/scores` what has recently finished, and a sync that
    read only the first would never mark anything final -- while one that read
    only the second would leave tomorrow's board with nothing to link to.
    Keyed by the event id they share, so a game in both is one game.
    """
    from shared.feeds.parlayapi import ParlayClient

    client = client or ParlayClient()
    keys = [sport_key] if isinstance(sport_key, str) else list(sport_key)
    res = {"league": league, "games": 0, "skipped": 0, "final": 0}

    events: dict[str, dict] = {}
    for key in keys:
        for fetch in (client.list_events, client.scores):
            try:
                for ev in fetch(key):
                    eid = ev.get("id")
                    if eid:
                        # The scores view wins on merge -- it is the later
                        # observation and the only one carrying `completed`.
                        events[eid] = {**events.get(eid, {}), **ev}
            except RuntimeError as e:
                # One dead competition must not cost the league the rest.
                # Soccer alone spans a dozen keys and any of them can 404
                # out of season.
                if verbose:
                    print(f"  {league} ({key}): {e}", file=sys.stderr)

    for eid, ev in events.items():
        home, away = ev.get("home_team"), ev.get("away_team")
        when = ev.get("commence_time")
        if not (home and away and when):
            res["skipped"] += 1
            continue
        status = "final" if ev.get("completed") else "scheduled"
        gid = identity.resolve_game(PARLAY_SOURCE, eid, league, when,
                                    home, away, status=status)
        if gid is None:
            res["skipped"] += 1
            if verbose:
                print(f"  {league} {eid} skipped: could not identify "
                      f"({away} @ {home})", file=sys.stderr)
            continue
        res["games"] += 1
        res["final"] += status == "final"
    if verbose:
        print(f"  {league:<10s} {res['games']} game(s), "
              f"{res['final']} final, {res['skipped']} skipped")
    return res


def run(days: int = 3, date: str | None = None, back: int = 1,
        verbose: bool = True, league: str | None = None) -> dict:
    """Sync a window around today.

    Defaults to yesterday through the day after tomorrow: yesterday so a late
    finish still lands, forward so tomorrow's board has something to link to.
    """
    if date:
        dates = [date]
    else:
        today = datetime.date.today()
        dates = [(today + datetime.timedelta(days=d)).isoformat()
                 for d in range(-back, days - back)]

    from shared import runlog

    api = MLBStats()
    want = (league or "").upper()
    total = {"games": 0, "skipped": 0, "parlay_games": 0}
    with runlog.track("sync_games") as run:
        if not want or want == LEAGUE:
            for d in sorted(dates):
                if verbose:
                    print(f"{d}:")
                r = sync_date(d, api=api, verbose=verbose)
                total["games"] += r["games"]
                total["skipped"] += r["skipped"]

        # EVERY OTHER LEAGUE, unless one was named. Not bounded by `dates`:
        # ParlayAPI's /events takes no date filter, so this is "whatever it
        # currently lists" rather than a window -- which is why --date only
        # affects the MLB half.
        others = {lg: sk for lg, sk in parlay_leagues().items()
                  if not want or lg.upper() == want}
        if others and not date:
            if verbose:
                print("other leagues (ParlayAPI, 0 credits):")
            for lg, sk in sorted(others.items()):
                r = sync_parlay_league(lg, sk, verbose=verbose)
                total["parlay_games"] += r["games"]
                total["skipped"] += r["skipped"]

        s = identity.stats()
        run.update(dates=len(dates), games_synced=total["games"],
                   parlay_games=total["parlay_games"],
                   skipped=total["skipped"], games_total=s["games"],
                   teams_total=s["teams"])
    if verbose:
        s = identity.stats()
        print(f"\n{total['games']} MLB + {total['parlay_games']} other "
              f"game(s) synced, {total['skipped']} skipped")
        print(f"  games table: {s['games']}, teams: {s['teams']}")
    return total


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--date", help="one YYYY-MM-DD")
    ap.add_argument("--days", type=int, default=3,
                    help="window size including today (default 3)")
    ap.add_argument("--back", type=int, default=1,
                    help="days before today to include (default 1)")
    ap.add_argument("--league", help="only this league (default: all)")
    a = ap.parse_args()
    run(days=a.days, date=a.date, back=a.back, league=a.league)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
