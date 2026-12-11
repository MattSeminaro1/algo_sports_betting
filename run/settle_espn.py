"""Settle non-MLB leagues from ESPN box scores.

    python -m run.settle_espn                    # yesterday, every league
    python -m run.settle_espn --days 7
    python -m run.settle_espn --date 2026-09-21 --league NFL
    python -m run.settle_espn --dry-run

THE COMPANION TO run/settle_outcomes.py, NOT A REPLACEMENT. That one owns MLB
and reads the MLB Stats API; this one owns everything else and reads ESPN.
They write the same `outcomes` table under different `source` values, and
SOURCE_RANK in shared/outcomestore.py decides who wins if they ever overlap --
`mlb_statsapi` 0, `espn` 1. MLB is not in SPORT_PATHS, so they do not overlap
today; the ranking is there for the day another league gets its own API.

WHY THIS EXISTS. `outcomes` had exactly one source and `games` one league, so
`result` could only ever be populated for MLB. Every NFL, WNBA, NBA, NHL and
CFB prop in the archive was ungradeable BY CONSTRUCTION -- not missing data, no
possible data.

A GAME IS LINKED, NEVER CREATED. `identity.link_game` matches ESPN's teams and
kickoff against the fixtures run/sync_games.py already wrote, and returns None
when it cannot. So a league whose names ESPN spells differently loses its
grades for that game rather than growing a second id for a fixture that
already exists -- the failure run/merge_teams.py had to repair by hand. Where
a fixture already exists twice, the result lands on one copy and
`outcomestore.relink_by_player` (inside materialize_graded) moves board rows
on the other copy across by player.

ONLY FINAL GAMES. A box score read mid-game is a partial total, and `outcomes`
has no way to record "so far" -- stored, it would grade a prop against a number
the game had not finished producing.
"""

from __future__ import annotations

import argparse
import datetime
import sys

from shared import identity, outcomestore
from shared.feeds import espn

SOURCE = "espn"


def settle_game(client: espn.Espn, league: str, game: dict,
                dry_run: bool = False, verbose: bool = True) -> dict:
    """One final game: link it, resolve its players, record every stat."""
    res = {"rows": 0, "unresolved": 0, "linked": 0, "skipped": 0}

    gid = identity.link_game(
        SOURCE, game["event_id"], league, game["commence_time"],
        game["home"]["name"], game["away"]["name"],
        game["home"]["abbr"], game["away"]["abbr"])
    if gid is None:
        res["skipped"] = 1
        if verbose:
            print(f"    {game['away']['name']} @ {game['home']['name']}: "
                  f"no matching fixture -- run sync_games first",
                  file=sys.stderr)
        return res
    res["linked"] = 1

    try:
        summary = client.summary(league, game["event_id"])
    except RuntimeError as e:
        res["skipped"] = 1
        print(f"    {game['event_id']}: {e}", file=sys.stderr)
        return res

    rows = []
    for entry in espn.player_stats(summary, league):
        pid = identity.resolve_player(
            SOURCE, entry["player"], league,
            source_id=str(entry["espn_id"]) if entry.get("espn_id") else None,
            team=entry.get("team"), team_abbr=entry.get("team_abbr"))
        if pid is None:          # ambiguous -- identity_conflicts has it
            res["unresolved"] += 1
            continue
        for stat_key, value in entry["stats"].items():
            rows.append({"game_id": gid, "player_id": pid,
                         "stat_key": stat_key, "value": value,
                         "source": SOURCE})

    res["rows"] = len(rows) if dry_run else outcomestore.record_many(rows)
    if verbose:
        print(f"    {gid:<44} {res['rows']:5d} values"
              + (f"  ({res['unresolved']} unresolved)"
                 if res["unresolved"] else ""))
    return res


def settle_date(date: str, league: str, client: espn.Espn | None = None,
                dry_run: bool = False, verbose: bool = True,
                sync_first: bool = True) -> dict:
    """Every final game in one league on one date. Safe to re-run.

    SYNCS THE FIXTURES FOR THIS DATE FIRST, because otherwise the two windows
    have to be kept in step by hand and silently are not: settling three days
    back against a schedule synced one day back skipped 93 of 118 finished
    games with "no matching fixture". Same source, same call -- ESPN already
    told us the game exists by returning its box score.
    """
    client = client or espn.Espn()
    res = {"games": 0, "linked": 0, "skipped": 0, "rows": 0, "unresolved": 0}

    if sync_first and not dry_run:
        from run.sync_games import sync_espn_date

        sync_espn_date(league, date, client=client, verbose=False)

    try:
        games = client.final_games(league, date)
    except (RuntimeError, KeyError) as e:
        print(f"  {league} {date}: {e}", file=sys.stderr)
        return res

    if verbose and games:
        print(f"  {league} {date}: {len(games)} final")
    for g in games:
        res["games"] += 1
        r = settle_game(client, league, g, dry_run=dry_run, verbose=verbose)
        for k in ("rows", "unresolved", "linked", "skipped"):
            res[k] += r[k]
    return res


def run(days: int = 1, date: str | None = None, league: str | None = None,
        dry_run: bool = False, verbose: bool = True) -> dict:
    if date:
        dates = [date]
    else:
        # Yesterday by default, for the same reason settle_outcomes uses it:
        # today's games are still being played.
        today = datetime.date.today()
        dates = [(today - datetime.timedelta(days=d + 1)).isoformat()
                 for d in range(days)]

    want = (league or "").upper()
    leagues = [lg for lg in espn.SPORT_PATHS if not want or lg == want]
    if want and not leagues:
        print(f"no ESPN path for {want}; known: "
              f"{', '.join(espn.SPORT_PATHS)}", file=sys.stderr)
        return {}

    from shared import runlog

    client = espn.Espn()
    total = {"games": 0, "linked": 0, "skipped": 0, "rows": 0,
             "unresolved": 0}
    with runlog.track("settle_espn") as rec:
        for d in sorted(dates):
            for lg in leagues:
                r = settle_date(d, lg, client=client, dry_run=dry_run,
                                verbose=verbose)
                for k in total:
                    total[k] += r[k]

        # Same capture-now rule as settle_outcomes: batch_pickem/scrape.py
        # prunes the board on every run, so a leg not captured before the next
        # scrape is gone from the record until a backfill re-derives it.
        captured = 0 if dry_run else outcomestore.materialize_graded()
        s = outcomestore.stats()
        rec.update(dry_run=dry_run, dates=len(dates),
                   leagues=len(leagues), **total,
                   outcomes_total=s["outcomes"], graded_captured=captured)

    if verbose:
        print(f"\n{total['games']} final game(s), {total['linked']} linked, "
              f"{total['skipped']} skipped, {total['rows']:,} values"
              f"{' [dry-run]' if dry_run else ''}")
        if total["unresolved"]:
            print(f"  {total['unresolved']} player(s) unresolved -- see "
                  f"identity_conflicts")
        if captured:
            print(f"  captured {captured:,} newly gradeable leg(s)")
    return total


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", help="one YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--days", type=int, default=1,
                    help="how many days back to settle (default 1)")
    ap.add_argument("--league", help=f"one of {', '.join(espn.SPORT_PATHS)}")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    run(days=a.days, date=a.date, league=a.league, dry_run=a.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
