"""Retain today's book consensus before the next run overwrites it.

    python -m run.snapshot_lines                     # data/matched_latest.jsonl
    python -m run.snapshot_lines --date 2026-09-03
    python -m run.snapshot_lines --dry-run

Run straight after the daily match, while the games are still ahead. Each row
of matched_latest.jsonl carries the devigged book consensus beside the
PrizePicks line -- and until now that file was overwritten every day, so the
one number the whole edge thesis rests on survived exactly 24 hours.

WHY IT MUST RUN PRE-GAME
------------------------
linestore refuses to write a line whose game has started, so a late run stores
nothing rather than storing something wrong. That is the intended behaviour,
but it means a run scheduled after first pitch silently collects no history --
watch the `frozen` count, which is the number of rows declined for that reason.

AND WHY `frozen` IS NOT THE WHOLE STORY
---------------------------------------
Running late is one of TWO ways to collect nothing. The other is running on
time over a file the 17:00 scan never refreshed, and `frozen` reads 0 for it:
yesterday's quotes really were taken before yesterday's first pitch, so
nothing was declined. That is what happened on 2026-10-02 -- see `run()` -- and
a scheduled run whose input slate is not today is now recorded FAILED rather
than ok. An explicit --file or --date is exempt, because a deliberate backfill
over an old slate is the point of those flags.

WHAT IT CANNOT DO
-----------------
matched_latest.jsonl carries `player_team` and no start time, so a player's
game is found by (team, slate date). A doubleheader is therefore unresolvable
from this file alone -- identity.game_for_team returns None rather than
guessing -- and those rows are skipped and counted. (Since 2026-10-15 a
fixture only ParlayAPI's /events knows about no longer counts against a game
another source confirms; see game_for_team.)

`no_game` IS MOSTLY THE FUTURE. A match file carries every slate on the board,
and only today's games resolve against today's date: on 2026-10-15, 5,834 of
8,827 rows were unresolved, and all but 2 of them play on a later day (CFB
Saturday, NFL Sunday, the NBA opener). They are snapshotted on their own day.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

from batch_pickem.league_markets import LEAGUES
from shared import identity, linestore

ROOT = Path(__file__).resolve().parent.parent
MATCHED = ROOT / "data" / "matched_latest.jsonl"


def slate_date(path: Path, override: str | None = None) -> str:
    """The local date this match file describes.

    The file's mtime, because a match is written minutes after it is taken. Not
    today's date: a backfill run tomorrow would otherwise look for tomorrow's
    games and find none.
    """
    if override:
        return override
    try:
        return datetime.date.fromtimestamp(path.stat().st_mtime).isoformat()
    except OSError:
        return datetime.date.today().isoformat()


def rows_from_matched(path: Path, date: str) -> tuple[list[dict], dict]:
    """Matched props -> closing-line rows, resolved to identity ids."""
    out: list[dict] = []
    diag = {"read": 0, "no_player": 0, "no_game": 0, "no_prob": 0}
    games: dict[tuple, str | None] = {}

    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                m = json.loads(line)
            except json.JSONDecodeError:
                continue
            diag["read"] += 1

            league = m.get("league")
            if m.get("fair_prob_over") is None:
                diag["no_prob"] += 1
                continue
            pid = identity.resolve_player(
                "parlayapi", m.get("player") or "", league,
                team_abbr=m.get("player_team"))
            if not pid:
                diag["no_player"] += 1
                continue

            key = (league, m.get("player_team"))
            if key not in games:
                team = identity.find_team(league, abbr=m.get("player_team"))
                games[key] = (identity.game_for_team(league, team, date)
                              if team else None)
            gid = games[key]
            if not gid:
                diag["no_game"] += 1
                continue

            out.append({
                "game_id": gid, "player_id": pid,
                "stat_key": (m.get("pp_stat") or "").strip().lower(),
                "market": m.get("market"), "book_line": m.get("book_line"),
                "fair_prob_over": m.get("fair_prob_over"),
                "n_books": m.get("n_books"), "dispersion": m.get("dispersion"),
                "pp_line": m.get("pp_line"), "pp_tier": m.get("pp_tier"),
                "line_match": m.get("line_match"),
                "commence_time": _commence(gid),
                "shift_prob_over": m.get("shift_prob_over"),
                "shift_method": m.get("shift_method"),
                "shift_sd": m.get("shift_sd"),
                "shift_guard": m.get("shift_guard"),
            })
    return out, diag


_COMMENCE: dict[str, str | None] = {}


def _commence(game_id: str) -> str | None:
    if game_id not in _COMMENCE:
        r = identity.db.connect().execute(
            "SELECT commence_time FROM games WHERE game_id=?",
            (game_id,)).fetchone()
        _COMMENCE[game_id] = r["commence_time"] if r else None
    return _COMMENCE[game_id]


def run(path: Path | None = None, date: str | None = None,
        dry_run: bool = False, verbose: bool = True) -> dict:
    # WAS THIS RUN TOLD WHICH FILE AND WHICH SLATE, or is it the 17:10
    # scheduled sweep taking both from whatever is on disk? Only the second
    # one can be fed a stale file without knowing, so only the second one is
    # held to the freshness rule below. An explicit --file or --date is a
    # backfill, and a backfill over an old slate is the POINT of it.
    asked_for = path is not None or date is not None
    path = path or MATCHED
    if not path.exists():
        print(f"no match file at {path}", file=sys.stderr)
        return {"written": 0}
    d = slate_date(path, date)
    # A SCHEDULED RUN OVER A FILE FROM AN EARLIER DAY COLLECTED NOTHING NEW,
    # and until now said `ok`. On 2026-10-02 the 17:00 scan died at 17:05:46
    # before writing matched_latest.jsonl, so this job ran at 17:10 against
    # 10-01's file, re-upserted the same 1,422 rows it had upserted the day
    # before (closing_lines total 8,373 -> 8,373), and recorded
    # {"slate": "2026-10-01", ... "frozen": 0} with status ok. The whole 10-02
    # pre-game consensus -- 1,095 legs over 7 games -- was simply skipped, and
    # the first thing to notice was a freshness check 38 hours later.
    #
    # `frozen` could not catch it, and this module's docstring used to name it
    # as the number to watch. frozen compares the quote's age to first pitch, and
    # yesterday's quotes are honestly pre-game for yesterday's games, so it was
    # 0 -- correctly. Nothing in the row said the input was a day old.
    stale = not asked_for and d != datetime.date.today().isoformat()
    rows, diag = rows_from_matched(path, d)

    if verbose:
        print(f"{path.name}: {diag['read']:,} matched props, slate {d}")
        if stale:
            print(f"  STALE INPUT: {path.name} is from {d}, not today "
                  f"({datetime.date.today().isoformat()}). The 17:00 scan did "
                  f"not refresh it, so this run collected no new closing "
                  f"lines.", file=sys.stderr)
        print(f"  resolved to a player+game: {len(rows):,}")
        if diag["no_prob"]:
            print(f"  no devigged probability : {diag['no_prob']:,}")
        if diag["no_player"]:
            print(f"  player unresolved       : {diag['no_player']:,}")
        if diag["no_game"]:
            print(f"  game unresolved         : {diag['no_game']:,} "
                  f"(run sync_games, or a doubleheader)")

    from shared import runlog

    if dry_run:
        return {"written": 0, "would_write": len(rows), **diag}

    # The file's mtime is when these quotes were taken, and the freeze compares
    # against it -- so a snapshot imported days later still stores the pre-game
    # numbers it actually held.
    try:
        taken = path.stat().st_mtime
    except OSError:
        taken = None
    with runlog.track("snapshot_lines") as run:
        res = linestore.record_many(rows, observed_ts=taken)
        s = linestore.stats()
        # `frozen` is THE number to watch. linestore refuses a quote taken
        # after first pitch, so a job that drifts later stores nothing while
        # exiting 0 -- and frozen climbing to match `read` is the only place
        # that shows up.
        run.update(slate=d, **diag, written=res["written"],
                   frozen=res["frozen"], lines_total=s["lines"],
                   line_matched=s["line_matched"])
        # THE WORK IS STILL DONE FIRST and the rows are still stored -- if
        # yesterday's snapshot is the one that was missed, this run is the
        # recovery of it, and refusing to write would throw that away. What
        # changes is only that the run stops reporting success for a slate it
        # did not collect.
        if stale:
            run.fail(f"input {path.name} is from {d}, not today "
                     f"({datetime.date.today().isoformat()}): the 17:00 scan "
                     f"did not refresh it, so no new closing lines were "
                     f"collected")
    if verbose:
        print(f"  stored {res['written']:,}"
              + (f", {res['frozen']:,} refused (game already started)"
                 if res["frozen"] else ""))
        s = linestore.stats()
        print(f"  closing_lines: {s['lines']:,} rows, "
              f"{s['line_matched']:,} at a matching line")
    return {**res, **diag}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--date", help="slate date (default: the file's mtime)")
    ap.add_argument("--file", type=Path, default=None)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    run(path=a.file, date=a.date, dry_run=a.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
