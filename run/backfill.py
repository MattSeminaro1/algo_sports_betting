"""Rebuild graded history from the raw board snapshots already on disk.

    python -m run.backfill              # every snapshot in data/raw
    python -m run.backfill --limit 2
    python -m run.backfill --dry-run

WHY THE RAW SNAPSHOTS AND NOT board_latest.jsonl
------------------------------------------------
data/raw holds the untouched JSON:API responses, so re-normalising them today
picks up fields the flattener did not keep when they were written -- `game_id`
above all, which parse.py only started keeping on 2026-09-03. board_latest.jsonl
is a lossy projection of the same data and cannot get those fields back.

This is the argument for keeping raw payloads generally: a parser improves,
and history improves with it.

ORDER MATTERS
-------------
    1. sync games for every date any snapshot covers -- the schedule is the
       only source that knows home from away, and nothing can link before the
       games exist;
    2. import boards oldest first, stamped with WHEN EACH WAS CAPTURED;
    3. settle those dates from box scores.

Run out of order and boards import unlinked. That is self-healing rather than
wrong -- a later pass links them -- but it wastes a pass.

POINT-IN-TIME
-------------
Every board is stamped with the snapshot's own capture time, not now. Stamped
with now, a board from last Tuesday claims we knew those lines today, which
reads as knowing them after the games finished, and every row is correctly but
uselessly excluded from grading. See boardstore.upsert.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

from batch_pickem.parse import normalize_snapshot
from batch_pickem.prizepicks import BoardSnapshot
from shared import boardstore, identity, outcomestore

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"

# pp_board_20260902_170019.json
_STAMP = re.compile(r"pp_board_(\d{8})_(\d{6})")


def snapshot_time(path: Path) -> float:
    """When this board was captured.

    The filename stamp is authoritative -- it is written at capture. mtime is
    the fallback and is less trustworthy: copying or restoring a file rewrites
    it, and a wrong capture time silently changes which rows are gradeable.
    """
    m = _STAMP.search(path.name)
    if m:
        try:
            return datetime.datetime.strptime(
                m.group(1) + m.group(2), "%Y%m%d%H%M%S").timestamp()
        except ValueError:
            pass
    return path.stat().st_mtime


def load_rows(path: Path) -> list[dict]:
    """Normalised board rows from a raw snapshot, with today's parser."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return normalize_snapshot(BoardSnapshot(
        fetched_at=data.get("fetched_at", 0),
        leagues=data.get("leagues", []),
        responses=data.get("responses", {})))


def slate_dates(rows: list[dict], league: str = "MLB") -> set[str]:
    """Local dates the games on this board are played on.

    Local, not UTC: settle_outcomes and sync_games both address MLB's schedule
    by its own calendar date, and a 19:05 Eastern start is the next UTC day.
    """
    out = set()
    for r in rows:
        if r.get("league") != league:
            continue
        st = r.get("start_time")
        if not st:
            continue
        try:
            out.add(datetime.datetime.fromisoformat(st).astimezone().date()
                    .isoformat())
        except (ValueError, TypeError):
            continue
    return out


def run(limit: int | None = None, dry_run: bool = False,
        league: str = "MLB", verbose: bool = True) -> dict:
    snaps = sorted(RAW_DIR.glob("pp_board_*.json"))
    if limit:
        snaps = snaps[-limit:]
    if not snaps:
        print(f"no snapshots in {RAW_DIR}", file=sys.stderr)
        return {"snapshots": 0}

    # --- pass 1: what do these boards cover? ---
    plan = []
    dates: set[str] = set()
    for p in snaps:
        rows = load_rows(p)
        d = slate_dates(rows, league)
        dates |= d
        plan.append((p, rows, snapshot_time(p), d))
        if verbose:
            when = datetime.datetime.fromtimestamp(snapshot_time(p))
            print(f"  {p.name}  {len(rows):,} rows  captured "
                  f"{when:%Y-%m-%d %H:%M}  covers {len(d)} date(s)")

    if verbose:
        print(f"\n{len(snaps)} snapshot(s) covering {len(dates)} slate date(s): "
              f"{', '.join(sorted(dates))}")
    if dry_run:
        return {"snapshots": len(snaps), "dates": len(dates), "dry_run": True}

    # --- pass 2: games first, so boards have something to link to ---
    from run import settle_outcomes, sync_games

    print("\n[1/3] syncing games from the schedule")
    for d in sorted(dates):
        sync_games.sync_date(d, verbose=False)
    print(f"  games: {identity.stats()['games']}")

    # --- pass 3: boards, oldest first, each at its own capture time ---
    print("[2/3] importing boards")
    imported = linked = 0
    for p, rows, when, _d in plan:
        subset = [r for r in rows if r.get("league") == league]
        n = boardstore.upsert(subset, source="scrape", observed_ts=when)
        imported += n
        if verbose:
            print(f"  {p.name}: {n:,} rows")
    con = boardstore._connect()
    linked = con.execute(
        "SELECT COUNT(*) FROM board WHERE game_id IS NOT NULL").fetchone()[0]

    # --- pass 4: what happened ---
    print("[3/3] settling from box scores")
    values = 0
    for d in sorted(dates):
        r = settle_outcomes.settle_date(d, verbose=False)
        values += r["rows"]
    print(f"  {values:,} values")

    # Capture into the permanent archive. This is what makes a backfill a
    # RESTORE: data/raw plus free APIs rebuild graded history that the live
    # board no longer holds, because every scrape prunes it after 36h.
    captured = outcomestore.materialize_graded()
    print(f"  captured {captured:,} graded leg(s)")

    legs = outcomestore.graded_legs(limit=1_000_000)
    if verbose:
        print(f"\nboard rows {imported:,} imported, {linked:,} linked to a game")
        print(f"GRADED LEGS: {len(legs):,}")
    return {"snapshots": len(snaps), "dates": len(dates), "rows": imported,
            "linked": linked, "values": values, "graded": len(legs)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--limit", type=int, help="only the N most recent snapshots")
    ap.add_argument("--league", default="MLB",
                    help="only this league has an outcome adapter today")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    run(limit=a.limit, dry_run=a.dry_run, league=a.league)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
