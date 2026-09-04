"""Create the games dimension from the league's own schedule.

    python -m run.sync_games                 # yesterday .. +2 days
    python -m run.sync_games --days 7
    python -m run.sync_games --date 2026-09-04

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


def run(days: int = 3, date: str | None = None, back: int = 1,
        verbose: bool = True) -> dict:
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
    total = {"games": 0, "skipped": 0}
    with runlog.track("sync_games") as run:
        for d in sorted(dates):
            if verbose:
                print(f"{d}:")
            r = sync_date(d, api=api, verbose=verbose)
            total["games"] += r["games"]
            total["skipped"] += r["skipped"]
        s = identity.stats()
        run.update(dates=len(dates), games_synced=total["games"],
                   skipped=total["skipped"], games_total=s["games"],
                   teams_total=s["teams"])
    if verbose:
        s = identity.stats()
        print(f"\n{total['games']} game(s) synced, {total['skipped']} skipped")
        print(f"  games table: {s['games']}, teams: {s['teams']}")
    return total


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--date", help="one YYYY-MM-DD")
    ap.add_argument("--days", type=int, default=3,
                    help="window size including today (default 3)")
    ap.add_argument("--back", type=int, default=1,
                    help="days before today to include (default 1)")
    a = ap.parse_args()
    run(days=a.days, date=a.date, back=a.back)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
