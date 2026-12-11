"""When are the lines most accurate, and how much should a gap be trusted?

    python -m run.timing_edge                    # accuracy by time-to-game
    python -m run.timing_edge --gaps             # does a bigger gap pay?
    python -m run.timing_edge --days 14 --csv

THREE QUESTIONS, ONE DATASET:

  1. How do the book and PrizePicks lines move as the game approaches?
  2. What actually happened?
  3. Therefore: how much is a gap worth, and when should a bet be placed?

Answering them needs the event archive (movement, per observation, with a
countdown) joined to graded_legs (the result). That join is exact because the
archive now carries `projection_id`, PrizePicks' own key, which appears on 100%
of graded rows. Before 2026-09-19 it carried neither, and the join had to be a
fuzzy match on player name -- the comparison shared/identity.py exists to make
unnecessary.

WHAT THE BUCKETS MEAN. Every observation is placed in a time-to-game bucket and
scored two ways:

  * CALIBRATION -- the book's devigged P(over) against what actually happened.
    A gap near zero means the book was honest at that distance from kickoff.
    Where it is consistently non-zero, the market was still wrong, which is
    where an edge lives.

  * THE PRIZEPICKS SIDE -- how often the side this app would have recommended
    actually hit. That is the number to bet on, as distinct from whether the
    book was right.

READ THE `legs` COLUMN FIRST. A 70% hit rate over 12 legs is noise. The
bucketing is deliberately coarse for that reason, and buckets under
MIN_LEGS are marked rather than hidden -- a thin bucket is a fact about
coverage, and hiding it would make the table look more certain than it is.
"""

from __future__ import annotations

import argparse
import collections
import csv
import glob
import gzip
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVENTS = ROOT / "data" / "events"

# Hours before first pitch. Coarse on purpose: the question is "the night
# before vs the hour before", not a smooth curve nobody has the sample size
# to resolve.
BUCKETS = [
    ("24h+", 24.0, math.inf),
    ("12-24h", 12.0, 24.0),
    ("6-12h", 6.0, 12.0),
    ("3-6h", 3.0, 6.0),
    ("1-3h", 1.0, 3.0),
    ("<1h", 0.0, 1.0),
    ("in-game", -math.inf, 0.0),
]

MIN_LEGS = 30


def _partitions(days: int) -> list[Path]:
    found: list[Path] = []
    for pat in ("matched.jsonl", "matched.jsonl.gz"):
        found += [Path(p) for p in glob.glob(str(EVENTS / "date=*" / "venue=board_live" / pat))]
    found.sort(key=lambda p: p.parent.parent.name, reverse=True)
    return found[:days]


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
                    continue


def _results() -> dict[str, dict]:
    """projection_id -> the graded result. Pushes excluded."""
    from shared import db

    rows = db.connect().execute(
        "SELECT projection_id, over_hit, is_push, value, line "
        "FROM graded_legs WHERE is_push = 0").fetchall()
    return {str(r["projection_id"]): dict(r) for r in rows}


def _bucket(secs: int) -> str:
    hrs = secs / 3600.0
    for label, lo, hi in BUCKETS:
        if lo <= hrs < hi:
            return label
    return "in-game"


def collect(days: int) -> tuple[list[dict], dict]:
    """(per-bucket stats, coverage diagnostics)."""
    results = _results()
    acc = collections.defaultdict(lambda: {
        "obs": 0, "graded": 0, "pred": 0.0, "hit": 0,
        "pp_hit": 0, "gap_abs": 0.0, "gap_n": 0, "moved": 0,
    })
    diag = {"rows": 0, "with_key": 0, "joined": 0, "last_line": {}}
    last_line: dict[str, float] = {}

    for d in _rows(_partitions(days)):
        secs = d.get("secs_to_game")
        if secs is None:
            continue
        diag["rows"] += 1
        pid = d.get("projection_id")
        if pid:
            diag["with_key"] += 1

        b = acc[_bucket(secs)]
        b["obs"] += 1

        pp, bk = d.get("pp_line"), d.get("book_line")
        if pp is not None and bk is not None:
            b["gap_abs"] += abs(pp - bk)
            b["gap_n"] += 1
            # Did the PrizePicks line change from the last time we saw this
            # projection? That is line MOVEMENT, distinct from the PP-vs-book
            # gap, and it is what "lines settle near kickoff" would look like.
            #
            # KEYED ON projection_id, NOT player+stat, and that is what keeps
            # tonight's Points separate from tomorrow's. PrizePicks issues a
            # new projection per game, so a pid is already scoped to one game
            # and "the line moved" can never mean "a different game answered".
            # run/line_history.py had to solve the same problem the hard way
            # (see by_game there) because most archived rows predate the key.
            if pid:
                prev = last_line.get(pid)
                if prev is not None and prev != pp:
                    b["moved"] += 1
                last_line[pid] = pp

        res = results.get(str(pid)) if pid else None
        if not res:
            continue
        diag["joined"] += 1
        b["graded"] += 1

        p_over = d.get("fair_prob_over")
        if p_over is not None:
            b["pred"] += p_over
            b["hit"] += res["over_hit"]

        # Did the side this app would have recommended actually land?
        side = d.get("pp_side")
        if side == "Over":
            b["pp_hit"] += res["over_hit"]
        elif side == "Under":
            b["pp_hit"] += 1 - res["over_hit"]

    out = []
    for label, _lo, _hi in BUCKETS:
        b = acc.get(label)
        if not b or not b["obs"]:
            continue
        out.append({
            "window": label,
            "observations": b["obs"],
            "avg_line_gap": round(b["gap_abs"] / b["gap_n"], 3) if b["gap_n"] else None,
            "pct_moved": round(100.0 * b["moved"] / b["gap_n"], 1) if b["gap_n"] else None,
            "legs": b["graded"],
            "predicted": round(b["pred"] / b["graded"], 4) if b["graded"] else None,
            "observed": round(b["hit"] / b["graded"], 4) if b["graded"] else None,
            "calib_gap": round((b["hit"] - b["pred"]) / b["graded"], 4) if b["graded"] else None,
            "pp_side_rate": round(b["pp_hit"] / b["graded"], 4) if b["graded"] else None,
            "thin": b["graded"] < MIN_LEGS,
        })
    return out, diag


def by_gap(days: int) -> list[dict]:
    """Does a bigger PrizePicks-vs-book gap actually pay?"""
    results = _results()
    acc = collections.defaultdict(lambda: {"legs": 0, "pp_hit": 0})
    bands = [("exact", 0.0, 0.01), ("0-5%", 0.01, 0.05),
             ("5-15%", 0.05, 0.15), ("15%+", 0.15, math.inf)]

    for d in _rows(_partitions(days)):
        pid = d.get("projection_id")
        res = results.get(str(pid)) if pid else None
        if not res:
            continue
        edge = d.get("line_edge")
        if edge is None:
            continue
        label = next((n for n, lo, hi in bands if lo <= edge < hi), "15%+")
        a = acc[label]
        a["legs"] += 1
        side = d.get("pp_side")
        if side == "Over":
            a["pp_hit"] += res["over_hit"]
        elif side == "Under":
            a["pp_hit"] += 1 - res["over_hit"]

    return [{
        "line_gap": n,
        "legs": acc[n]["legs"],
        "pp_side_rate": round(acc[n]["pp_hit"] / acc[n]["legs"], 4) if acc[n]["legs"] else None,
        "thin": acc[n]["legs"] < MIN_LEGS,
    } for n, _lo, _hi in bands if acc[n]["legs"]]


def main() -> int:
    ap = argparse.ArgumentParser(description="line accuracy vs time to game")
    ap.add_argument("--days", type=int, default=7, help="archive partitions to read")
    ap.add_argument("--gaps", action="store_true", help="bucket by line gap instead of time")
    ap.add_argument("--csv", action="store_true")
    args = ap.parse_args()

    rows = by_gap(args.days) if args.gaps else collect(args.days)[0]

    if args.csv:
        if not rows:
            return 1
        w = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
        return 0

    if args.gaps:
        print("Does a softer PrizePicks line actually pay?\n")
        print(f"  {'line gap':<10} {'legs':>7} {'pp side hit':>12}")
        for r in rows:
            mark = "  (thin)" if r["thin"] else ""
            print(f"  {r['line_gap']:<10} {r['legs']:>7,} {str(r['pp_side_rate']):>12}{mark}")
        return 0

    stats, diag = collect(args.days)
    if not stats:
        print("no observations carrying secs_to_game", file=sys.stderr)
        return 1

    print("Line accuracy by time to game\n")
    print(f"  {'window':<9} {'obs':>9} {'gap':>6} {'moved%':>7} "
          f"{'legs':>6} {'pred':>7} {'actual':>7} {'calib':>7} {'pp side':>8}")
    for r in stats:
        mark = " (thin)" if r["thin"] and r["legs"] else ""
        print(f"  {r['window']:<9} {r['observations']:>9,} "
              f"{str(r['avg_line_gap'] or '-'):>6} {str(r['pct_moved'] or '-'):>7} "
              f"{r['legs']:>6,} {str(r['predicted'] or '-'):>7} "
              f"{str(r['observed'] or '-'):>7} {str(r['calib_gap'] or '-'):>7} "
              f"{str(r['pp_side_rate'] or '-'):>8}{mark}")

    print(f"\n  observations {diag['rows']:,} | carrying projection_id "
          f"{diag['with_key']:,} | joined to a result {diag['joined']:,}")
    if diag["with_key"] < diag["rows"]:
        print("  note: rows archived before 2026-09-19 carry no join key and "
              "cannot reach a result.", file=sys.stderr)
    if diag["joined"] == 0:
        print("  nothing joined yet -- graded_legs covers MLB only, and a leg "
              "grades the morning after its game.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
