"""Record what actually happened, from MLB's official box scores.

    python -m run.settle_outcomes                  # yesterday
    python -m run.settle_outcomes --date 2026-09-02
    python -m run.settle_outcomes --days 7         # backfill a week
    python -m run.settle_outcomes --dry-run

WHY THIS AND NOT THE KALSHI PATH
--------------------------------
batch_pickem/settle_board.py grades against Kalshi's settled markets, which is
free and clever but bounded by what Kalshi chose to list -- a subset of a
subset. statsapi.mlb.com is the box score itself: every player, every stat,
every game, free and official. It is the ground truth Kalshi is derived from.

Both are kept. outcomes.source is in the primary key precisely so the two can
disagree visibly (`outcomestore.disagreements()`), which is the cheapest test
of a parser that exists.

ONLY FINAL GAMES
----------------
A live game's box score has the same shape as a final one. Recording it stores
a partial line as a settled value -- 1-for-2 in the third inning is
indistinguishable from 1-for-2 at the end -- and nothing downstream could ever
detect it. Every game is checked against the schedule's abstractGameState and
skipped unless Final.

IDENTITY, NOT NAMES
-------------------
gamePk and MLB's player id go straight into shared/identity.py as source ids,
so these outcomes land on the same keys the board resolves to. A player the
resolver refuses to place (an ambiguous name with no team) is counted and
skipped, never guessed onto an id.
"""

from __future__ import annotations

import argparse
import datetime
import sys

from batch_pickem.mlb_stats import STAT_EXTRACTORS, MLBStats
from shared import identity, outcomestore

SOURCE = "mlb_statsapi"
LEAGUE = "MLB"

# The two stat dicts a box score carries per player, and the STAT_EXTRACTORS
# group each belongs to.
_GROUPS = {"hitting": "batting", "pitching": "pitching"}


def _extractors_for(group: str):
    return {stat: fn for stat, (grp, fn) in STAT_EXTRACTORS.items()
            if grp == group}


def _side_players(box: dict, side: str) -> dict:
    return (box.get("teams", {}).get(side, {}) or {}).get("players", {}) or {}


def rows_for_game(box: dict, game_id: str, teams: dict,
                  resolver=identity.resolve_player) -> tuple[list[dict], int]:
    """Every (player, stat, value) in one final box score.

    Returns (rows, unresolved). `teams` is {"home": name, "away": name} so a
    player carries the team that disambiguates a shared name.
    """
    rows: list[dict] = []
    unresolved = 0
    for side in ("home", "away"):
        team = teams.get(side)
        for entry in _side_players(box, side).values():
            person = entry.get("person") or {}
            name, mlb_id = person.get("fullName"), person.get("id")
            if not name or mlb_id is None:
                continue
            pid = resolver(SOURCE, name, LEAGUE, source_id=str(mlb_id),
                           team=team)
            if pid is None:      # ambiguous -- identity_conflicts has it
                unresolved += 1
                continue
            stats = entry.get("stats") or {}
            for group, box_key in _GROUPS.items():
                blob = stats.get(box_key) or {}
                if not blob:
                    continue
                for stat_key, extract in _extractors_for(group).items():
                    v = extract(blob)
                    if v is None:
                        continue
                    rows.append({"game_id": game_id, "player_id": pid,
                                 "stat_key": stat_key, "value": v,
                                 "source": SOURCE})
    return rows, unresolved


def settle_date(date: str, api: MLBStats | None = None,
                dry_run: bool = False, verbose: bool = True) -> dict:
    """Record every final game on one date. Safe to re-run."""
    api = api or MLBStats()
    games = api.schedule(date)
    res = {"date": date, "games": 0, "skipped": 0, "rows": 0, "unresolved": 0}

    for g in games:
        pk = g.get("gamePk")
        state = (g.get("status") or {}).get("abstractGameState")
        if pk is None:
            continue
        if state != "Final":
            res["skipped"] += 1
            if verbose:
                print(f"  {pk} skipped: {state or 'unknown state'}")
            continue

        t = g.get("teams") or {}
        home = ((t.get("home") or {}).get("team") or {}).get("name")
        away = ((t.get("away") or {}).get("team") or {}).get("name")
        gid = identity.resolve_game(
            SOURCE, str(pk), LEAGUE, g.get("gameDate") or date,
            home, away, status="final")
        if gid is None:
            res["skipped"] += 1
            if verbose:
                print(f"  {pk} skipped: could not identify the game "
                      f"({away} @ {home})")
            continue

        try:
            box = api.boxscore(pk)
        except RuntimeError as e:
            res["skipped"] += 1
            print(f"  {pk} box score unavailable: {e}", file=sys.stderr)
            continue

        rows, unresolved = rows_for_game(box, gid, {"home": home, "away": away})
        res["unresolved"] += unresolved
        res["games"] += 1
        if not dry_run:
            res["rows"] += outcomestore.record_many(rows)
        else:
            res["rows"] += len(rows)
        if verbose:
            print(f"  {gid:<34} {len(rows):5d} values"
                  + (f"  ({unresolved} unresolved)" if unresolved else ""))
    return res


def run(days: int = 1, date: str | None = None, dry_run: bool = False,
        verbose: bool = True) -> dict:
    if date:
        dates = [date]
    else:
        # Yesterday by default: today's games are still being played, and a
        # partial box score must never be stored as a settled value.
        today = datetime.date.today()
        dates = [(today - datetime.timedelta(days=d + 1)).isoformat()
                 for d in range(days)]

    from shared import runlog

    api = MLBStats()
    total = {"games": 0, "skipped": 0, "rows": 0, "unresolved": 0}
    with runlog.track("settle_outcomes") as run:
        for d in sorted(dates):
            if verbose:
                print(f"{d}:")
            r = settle_date(d, api=api, dry_run=dry_run, verbose=verbose)
            for k in total:
                total[k] += r[k]
        # Capture gradeable legs into the permanent archive NOW, while the
        # board still holds them. batch_pickem/scrape.py prunes anything older
        # than 36h on every run, so a leg not captured before the next scrape
        # is gone from the record until a backfill re-derives it from raw.
        captured = 0 if dry_run else outcomestore.materialize_graded()
        # Correlation is measured FROM the graded archive, so it is only as
        # current as the last capture. Refreshed here rather than on a
        # schedule of its own, because the two can never then disagree about
        # which slates they have seen.
        if not dry_run and captured:
            from shared import correlations
            correlations.refresh(by_stat=True)
            correlations.refresh(by_stat=False)
        s = outcomestore.stats()
        # `disputed` is the number worth watching over time: two independent
        # feeds disagreeing about one stat means a parser is broken, and it is
        # the only signal that finds that without anyone suspecting it.
        run.update(dry_run=dry_run, dates=len(dates), **total,
                   outcomes_total=s["outcomes"], graded_captured=captured,
                   disputed=len(outcomestore.disagreements()))
    if verbose and captured:
        print(f"  captured {captured:,} newly gradeable leg(s)")

    if verbose:
        print(f"\n{total['games']} final game(s), {total['skipped']} skipped, "
              f"{total['rows']:,} values{' [dry-run]' if dry_run else ''}")
        if total["unresolved"]:
            print(f"  {total['unresolved']} player(s) unresolved -- see "
                  f"identity_conflicts")
        s = outcomestore.stats()
        print(f"  stored: {s['outcomes']:,} values across {s['games']} games, "
              f"{s['players']} players, {s['stat_keys']} stats")
        bad = outcomestore.disagreements()
        if bad:
            print(f"  !! {len(bad)} value(s) disputed between sources:")
            for d in bad[:10]:
                print(f"     {d['player_id']} {d['stat_key']}: {d['values']}")
    return total


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--date", help="one YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--days", type=int, default=1,
                    help="how many days back to settle (default 1)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    run(days=a.days, date=a.date, dry_run=a.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
