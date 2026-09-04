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

WHAT IT CANNOT DO
-----------------
matched_latest.jsonl carries `player_team` and no start time, so a player's
game is found by (team, slate date). A doubleheader is therefore unresolvable
from this file alone -- identity.game_for_team returns None rather than
guessing -- and those rows are skipped and counted.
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
    path = path or MATCHED
    if not path.exists():
        print(f"no match file at {path}", file=sys.stderr)
        return {"written": 0}
    d = slate_date(path, date)
    rows, diag = rows_from_matched(path, d)

    if verbose:
        print(f"{path.name}: {diag['read']:,} matched props, slate {d}")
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
