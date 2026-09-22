"""Put today's confirmed MLB lineups into board.db, for the live app to read.

    python -m run.sync_lineups
    python -m run.sync_lineups --date 2026-09-19
    python -m run.sync_lineups --dry-run

batch_pickem/lineups.py fetches this already, but returns an in-process
dataclass the Elixir side cannot see. This is the bridge: same fetch, written
to `lineups` in board.db, which both runtimes read.

RUN IT REPEATEDLY. A lineup posted at noon is not final -- scratches happen up
to first pitch, and a confirmation is only worth what its timestamp says. The
rows are upserted, so running it every 30 minutes through the afternoon
costs nothing and keeps `updated` honest.
"""

from __future__ import annotations

import argparse
import datetime
import sys

from shared import db, lineupstore, runlog


def sync(date: str | None = None, dry_run: bool = False) -> dict:
    from batch_pickem.lineups import fetch_lineups

    date = date or datetime.date.today().isoformat()
    lu = fetch_lineups(date)

    rows = [
        {"game_date": date, "player_key": key, "role": "hitter",
         "team": info.team, "slot": info.slot, "expected_pa": info.expected_pa}
        for key, info in lu.hitters.items()
    ] + [
        {"game_date": date, "player_key": key, "role": "pitcher",
         "team": team, "slot": None, "expected_pa": None}
        for key, team in lu.probable_pitchers.items()
    ]

    res = {"date": date, "hitters": len(lu.hitters),
           "pitchers": len(lu.probable_pitchers), "written": 0, "pruned": 0}

    if dry_run:
        print(f"{date}: {res['hitters']} hitters, {res['pitchers']} probables "
              "(dry run, nothing written)")
        return res

    # NOT CLOSED. db.connect() is a thread-local CACHED connection, so
    # closing it here left runlog._finish() holding a closed handle --
    # its UPDATE raised, _finish swallows exceptions, and the run sat at
    # `running` for two days before the watchdog reported it as an orphan.
    con = db.connect()
    res["written"] = lineupstore.record(rows, con)
    res["pruned"] = lineupstore.prune(con=con)
    con.commit()

    print(f"{date}: {res['hitters']} confirmed hitters, "
          f"{res['pitchers']} probable pitchers -> {res['written']} rows")
    if res["pruned"]:
        print(f"  pruned {res['pruned']} rows older than 7 days")
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--date", help="YYYY-MM-DD (default today)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if a.dry_run:
        sync(a.date, dry_run=True)
        return 0

    with runlog.track("sync_lineups") as run:
        run.update(**sync(a.date))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
