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
import gzip
import json
import re
import sys
from pathlib import Path

from batch_pickem.parse import normalize_snapshot
from batch_pickem.prizepicks import BoardSnapshot
from shared import boardstore, db, identity, outcomestore

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"

# pp_board_20260902_170019.json
_STAMP = re.compile(r"pp_board_(\d{8})_(\d{6})")


def snapshots() -> list[Path]:
    """Every board snapshot, compressed or not, oldest first.

    The glob is `.json*`, not `.json`. It was `.json`, and snapshots get
    gzipped as they age -- so this returned the newest handful and silently
    skipped 51 of 58 files. A backfill that cannot see 88% of the history it
    exists to replay reports success on almost nothing.

    Sorted by the capture stamp in the name rather than by filename, so a
    `.json` and a `.json.gz` interleave in true chronological order instead of
    grouping by extension.
    """
    return sorted(RAW_DIR.glob("pp_board_*.json*"), key=snapshot_time)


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


def read_snapshot(path: Path) -> dict:
    """Parse a snapshot whether or not it has been compressed.

    Snapshots are gzipped once they age, so a reader that only handles plain
    JSON can see the newest few and none of the history -- which is the exact
    opposite of what a backfill is for.
    """
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(path.read_text(encoding="utf-8"))


def load_rows(path: Path) -> list[dict]:
    """Normalised board rows from a raw snapshot, with today's parser."""
    data = read_snapshot(path)
    return normalize_snapshot(BoardSnapshot(
        fetched_at=data.get("fetched_at", 0),
        leagues=data.get("leagues", []),
        responses=data.get("responses", {})))


def slate_dates(rows: list[dict], league: str | None = "MLB") -> set[str]:
    """Local dates the games on this board are played on.

    Local, not UTC: settle_outcomes and sync_games both address a schedule by
    its own calendar date, and a 19:05 Eastern start is the next UTC day.

    `league=None` means every league on the board -- ESPN settles the rest.
    """
    out = set()
    for r in rows:
        if league is not None and r.get("league") != league:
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


def backfill_sides(verbose: bool = True) -> dict:
    """Fill graded_legs.wager_sides from the raw snapshots, by projection id.

    Surgical on purpose. The full replay round-trips every projection through
    `board`, which is pruned at 36h and would be re-inflated with hundreds of
    thousands of rows to recover one string per leg. This reads the snapshots
    and updates the archive directly.

    Only fills NULLs, and only from a snapshot that actually carried the field
    -- a leg whose side was never captured stays NULL, which is the truthful
    answer and the one the tier splits know how to exclude.
    """
    sides: dict[str, str] = {}
    snaps = snapshots()
    for p in snaps:
        try:
            doc = read_snapshot(p)
        except (OSError, ValueError) as e:
            if verbose:
                print(f"  {p.name}: unreadable ({type(e).__name__})")
            continue
        for item in _resources(doc):
            a = item.get("attributes") or {}
            if "odds_type" not in a:
                continue
            pid, raw = str(item.get("id") or ""), a.get("allowed_wager_types")
            if pid and raw:
                sides[pid] = boardstore._wager_sides({"allowed_wager_types": raw})

    if verbose:
        print(f"  {len(snaps)} snapshot(s) -> sides for {len(sides):,} "
              f"projection(s)")
    if not sides:
        return {"snapshots": len(snaps), "known": 0, "updated": 0}

    con = db.connect()
    todo = [(sides[r[0]], r[0]) for r in con.execute(
        "SELECT projection_id FROM graded_legs WHERE wager_sides IS NULL")
        if r[0] in sides]
    with db.write_lock:
        con.executemany(
            "UPDATE graded_legs SET wager_sides = ? WHERE projection_id = ?",
            todo)
        con.commit()
    remaining = con.execute(
        "SELECT COUNT(*) FROM graded_legs WHERE wager_sides IS NULL"
    ).fetchone()[0]
    if verbose:
        print(f"  updated {len(todo):,} graded leg(s); {remaining:,} still "
              f"unknown (no snapshot carried them)")
    return {"snapshots": len(snaps), "known": len(sides),
            "updated": len(todo), "still_null": remaining}


def _resources(node):
    """Every JSON:API resource in a document, at any depth."""
    if isinstance(node, dict):
        if isinstance(node.get("attributes"), dict):
            yield node
        for v in node.values():
            yield from _resources(v)
    elif isinstance(node, list):
        for v in node:
            yield from _resources(v)


def run(limit: int | None = None, dry_run: bool = False,
        league: str | None = "MLB", verbose: bool = True) -> dict:
    """Replay every snapshot. `league=None` restores EVERY league, not just MLB.

    All-leagues mode is what makes the non-MLB archive recoverable at all: the
    board table holds ~36h, so by the time ESPN publishes a box score the rows
    it would grade are already pruned. data/raw still has them.
    """
    snaps = snapshots()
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
    # ESPN is the only source that can name a game already PLAYED, which is
    # every game a backfill cares about -- ParlayAPI's /events lists upcoming
    # fixtures only, so without this the restored boards have nothing to link
    # to and settle_espn has nothing to attach a box score to.
    if league is None:
        from shared.feeds import espn as _espn

        client = _espn.Espn()
        for lg in _espn.SPORT_PATHS:
            for d in sorted(dates):
                sync_games.sync_espn_date(lg, d, client=client, verbose=False)
    print(f"  games: {identity.stats()['games']}")

    # --- pass 3: boards, oldest first, each at its own capture time ---
    print("[2/3] importing boards")
    imported = linked = 0
    for p, rows, when, _d in plan:
        subset = (rows if league is None
                  else [r for r in rows if r.get("league") == league])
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
    if league is None:
        from run import settle_espn
        from shared.feeds import espn as _espn
        client = _espn.Espn()
        for lg in _espn.SPORT_PATHS:
            for d in sorted(dates):
                r = settle_espn.settle_date(d, lg, client=client,
                                            verbose=False, sync_first=False)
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
                    help="restore only this league (default MLB)")
    ap.add_argument("--all-leagues", action="store_true",
                    help="restore every league, settling non-MLB from ESPN")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sides-only", action="store_true",
                    help="only fill graded_legs.wager_sides from the raw "
                         "snapshots; does not touch board or outcomes")
    a = ap.parse_args()
    if a.sides_only:
        backfill_sides()
        return 0

    # A SCHEDULED JOB THAT LEAVES NO RUNLOG ROW IS INVISIBLE, and this became
    # one on 2026-09-26 when `algo - backfill graded` was registered to run
    # daily at 10:50. Until then it was only ever invoked by hand, where the
    # terminal is the record. Now it is the thing standing between the archive
    # and starving -- `materialize_graded` joins against a board the scrape has
    # already pruned -- so a silent failure would mean graded_legs quietly
    # returning to a few hundred rows a day with nothing to point at.
    #
    # Wraps the WORK, not the bookkeeping: run/compare_push.py had the block
    # around its final rec.update() and therefore recorded nothing when the
    # work itself failed, which is the one case a runlog row exists for.
    from shared import runlog

    with runlog.track("backfill") as rec:
        result = run(limit=a.limit, dry_run=a.dry_run,
                     league=None if a.all_leagues else a.league)
        rec.update(all_leagues=a.all_leagues, **(result or {}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
