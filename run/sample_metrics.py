"""Take one reading of every metric. Runs hourly.

    python -m run.sample_metrics
    python -m run.sample_metrics --backfill-now   # seed a first point

Cheap by construction: fifteen indexed COUNT(*)s against a 40MB database,
about 20ms. Hourly for a year is 8,760 rows per series -- a few megabytes for
the ability to see a trend rather than a snapshot.

WHY THIS AND NOT PROMETHEUS
---------------------------
Prometheus solves a problem this does not have: dozens of services, millions
of series, service discovery, a scrape protocol. Here there is one box, one
database, and fifteen numbers. A table and an hourly job is the whole thing,
and it leaves the data queryable by every tool already pointed at board.db --
Datasette, DuckDB, run.query, and Grafana.
"""

from __future__ import annotations

import argparse

from shared import metrics, runlog


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    with runlog.track("sample_metrics") as run:
        got = metrics.sample_all()
        # Flatlining is the failure this exists to catch -- every job exits 0
        # and the numbers quietly stop moving. Recorded per run so the digest
        # and the watchdog can read it without recomputing.
        stalled = [n for n in ("graded_legs", "outcomes", "closing_lines")
                   if metrics.flatlined(n, hours=48)]
        run.update(sampled=len(got), stalled=",".join(stalled) or None)

    if not a.quiet:
        for name, value in sorted(got.items()):
            print(f"  {name:<20} {value:,.2f}")
        if stalled:
            print(f"\n  NOT MOVING in 48h: {', '.join(stalled)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
