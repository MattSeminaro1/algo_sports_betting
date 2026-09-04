"""Launch Datasette over the archive.

    python -m run.explore                 # http://127.0.0.1:8790
    python -m run.explore --port 8790 --host 0.0.0.0

WHY DATASETTE AND NOT THE PAGE THIS REPLACED
--------------------------------------------
There was a hand-rolled /analytics page here: a SQL box, some canned queries,
a results table. Datasette does all of that and adds faceting, filters,
permalinked queries, CSV and JSON export, a free API and schema browsing --
for one pip install, from a project whose entire purpose is publishing a
SQLite database. Keeping the hand-rolled version would have meant maintaining
a worse one.

What did NOT move: /health. No off-the-shelf tool answers "did my Windows
scheduled task run, and was it killed mid-flight", and Grafana would mean a
SQLite datasource plugin plus another service to babysit on a box with one job.

SAFETY
------
Datasette exposes no write endpoints without a plugin, and the settings below
bound what a runaway query can do. The database is opened normally rather than
with --immutable: this one is written to continuously, and immutable mode
caches a snapshot that then goes stale.

REACHING IT FROM A PHONE
------------------------
Binds to localhost by default. Datasette ships no authentication, so do NOT
put it on 0.0.0.0 on an untrusted network. Expose it the way the rest of this
box is exposed -- through Tailscale, which does the identity part:

    tailscale serve --bg --https=8443 http://127.0.0.1:8790
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "deploy" / "datasette.yaml"

# A query that has not answered in 8s is a mistake, not a slow question -- the
# same ceiling the retired page used. max_returned_rows keeps a stray SELECT *
# from trying to render 66,000 rows.
SQL_TIME_LIMIT_MS = 8000
MAX_RETURNED_ROWS = 2000


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--host", default="127.0.0.1",
                    help="localhost by default; Datasette has no auth of its "
                         "own, so expose it via Tailscale rather than binding "
                         "it wide")
    a = ap.parse_args()

    from shared import db, views  # noqa: F401 -- views registers the view DDL
    db.connect()                  # apply any pending DDL before Datasette opens

    if not db.DB_PATH.exists():
        print(f"no database at {db.DB_PATH}", file=sys.stderr)
        return 1

    cmd = [sys.executable, "-m", "datasette", "serve", str(db.DB_PATH),
           "--host", a.host, "--port", str(a.port),
           "--setting", "sql_time_limit_ms", str(SQL_TIME_LIMIT_MS),
           "--setting", "max_returned_rows", str(MAX_RETURNED_ROWS),
           "--setting", "facet_time_limit_ms", "3000"]
    if CONFIG.exists():
        cmd += ["--metadata", str(CONFIG)]

    print(f"  archive:  {db.DB_PATH}  ({db.db_mb()} MB)")
    print(f"  browse:   http://{a.host}:{a.port}/board")
    print(f"  start at: http://{a.host}:{a.port}/board/graded_legs")
    if a.host == "127.0.0.1":
        print("\n  For the phone, expose it through Tailscale rather than "
              "binding wide:")
        print(f"    tailscale serve --bg --https=8443 http://127.0.0.1:{a.port}")
    print()
    try:
        return subprocess.call(cmd)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
