"""Replay the JSONL archive into board.db's `line_moves`.

    python -m run.backfill_moves            # everything not already there
    python -m run.backfill_moves --days 7
    python -m run.backfill_moves --dry-run

WHY THIS EXISTS. BoardLive.MoveRecorder writes a row the moment a line
changes, but only from the deploy that added it onward. The archive already
holds months of the same facts, so `line_moves` can be rebuilt from it rather
than starting empty and waiting.

That is the real point: `line_moves` is DERIVED. The archive stays the
complete, authoritative record; this table is a 40x-smaller index into it, and
losing it costs one replay rather than history.

IDEMPOTENT BY WATERMARK. It only inserts states newer than the newest
first_seen already in the table, so running it twice does not double the rows.
It is deliberately not a per-row existence check: at 6,725 rows a day that
would be a SELECT per candidate for no benefit.

THE WATERMARK ALSO MEANS THIS CANNOT UNDO A DELETION, which is deliberate.
77,358 pre-2026-09-19 rows were deleted on 2026-09-23 because the matcher was
not yet emitting `projection_id` (nor player_id, stat_key, or the american
prices), so they could never be graded -- see shared/movestore.py. The archive
still holds those days and is authoritative, but it lacks the same fields, so
replaying them would rebuild exactly the same unusable rows. Since the
watermark is MAX(first_seen), it will not.
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from shared import db, movestore

ROOT = Path(__file__).resolve().parent.parent
EVENTS = ROOT / "data" / "events"

# The same two things that make a series a series in Elixir. See
# BoardLive.MoveRecorder's moduledoc: dropping `book` makes seven bookmakers
# disagreeing look like movement; dropping projection_id merges two games.
def _series(d: dict) -> tuple:
    return (d.get("projection_id") or d.get("player"),
            d.get("market"),
            d.get("book"),
            d.get("pp_start_time"))


def _partitions(days: int | None) -> list[Path]:
    found = [Path(p) for p in
             glob.glob(str(EVENTS / "date=*" / "venue=*" / "matched.jsonl*"))]
    # By partition DATE, not mtime: a compactor rewriting yesterday's gzip
    # today would otherwise sort it ahead of today's live file.
    found.sort(key=lambda p: p.parent.parent.name)
    return found[-days:] if days else found


def _rows(paths: list[Path]):
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if not line.startswith('{"at"'):
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    # A partial final line is the normal result of reading a
                    # file a live writer is appending to.
                    continue


def _epoch(at: str | None) -> float | None:
    if not at:
        return None
    try:
        return datetime.fromisoformat(at.replace("Z", "+00:00")).replace(
            tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def backfill(days: int | None, dry_run: bool) -> int:
    con = db.connect()
    watermark = con.execute(
        "SELECT COALESCE(MAX(first_seen), 0) FROM line_moves").fetchone()[0]

    if watermark:
        print(f"resuming after {datetime.fromtimestamp(watermark, timezone.utc)}")

    last: dict[tuple, tuple] = {}
    pending: list[dict] = []
    scanned = skipped = 0

    for d in _rows(_partitions(days)):
        scanned += 1
        # No book quote is not a line state -- nothing to move against.
        if d.get("book_line") is None:
            continue

        key = _series(d)
        state = movestore.state_of(d)
        if last.get(key) == state:
            skipped += 1
            continue
        last[key] = state

        seen = _epoch(d.get("at"))
        # The watermark is applied AFTER change detection, not before: the
        # state a series was in before the watermark is what makes the first
        # post-watermark observation a change or not. Filtering first would
        # re-insert a row for every series on every run.
        if seen is None or seen <= watermark:
            continue

        pending.append({
            "projection_id": d.get("projection_id"),
            "player": d.get("player"),
            "player_id": d.get("player_id"),
            "league": d.get("league"),
            "sport": d.get("sport"),
            "stat_key": d.get("stat_key"),
            "market": d.get("market"),
            "board_line": d.get("pp_base_line"),
            "pp_line": d.get("pp_line"),
            "tier": d.get("pp_tier"),
            "board_source": d.get("board_source"),
            "book": d.get("book"),
            "book_line": d.get("book_line"),
            "over_american": d.get("over_american"),
            "under_american": d.get("under_american"),
            "fair_prob": d.get("fair_prob_over"),
            "edge": d.get("line_edge"),
            "pp_side": d.get("pp_side"),
            "start_time": d.get("pp_start_time"),
            "secs_to_game": d.get("secs_to_game"),
            "first_seen": seen,
        })

    ratio = scanned / len(pending) if pending else 0
    print(f"scanned {scanned:,} observations across {len(last):,} series")
    print(f"  {skipped:,} unchanged, {len(pending):,} states to write"
          + (f" ({ratio:.0f}x compression)" if ratio else ""))

    if dry_run:
        print("\n--dry-run: nothing written")
        return 0

    n = movestore.record(pending, con)
    con.commit()
    total = con.execute("SELECT COUNT(*) FROM line_moves").fetchone()[0]
    # Not closed -- see shared/movestore.py. db.connect() is cached per
    # thread, so closing it breaks every later caller in this process.
    print(f"\nwrote {n:,}. line_moves now holds {total:,} states.")
    print("Query it: SELECT * FROM v_edge  (board.db, live, in DBeaver)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, help="only the newest N partitions")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    return backfill(a.days, a.dry_run)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
