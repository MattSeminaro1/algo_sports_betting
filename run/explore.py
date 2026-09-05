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
Binds to localhost. Datasette ships no authentication, so it must never go on
0.0.0.0 -- that publishes the archive to the LAN. It is exposed the way the UI
already is, through Tailscale, which supplies the identity:

    python -m run.explore --setup-tailscale

which runs

    tailscale serve --bg --https=443 --set-path=/explore http://127.0.0.1:8790

putting it at https://<your-box>.ts.net/explore alongside the UI at /, on one
hostname and one certificate.

BASE_URL IS NOT OPTIONAL WHEN SERVED UNDER A PATH
Datasette builds absolute links from its own root. Proxied at /explore without
being told so, every link it renders points at / -- which is the UI -- and the
first click leaves the app. Hence --base-url, matching --set-path.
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


BASE_PATH = "/explore"


def tailscale_exe() -> str | None:
    import shutil
    return (shutil.which("tailscale")
            or next((p for p in (r"C:\Program Files\Tailscale\tailscale.exe",
                                 r"C:\Program Files (x86)\Tailscale\tailscale.exe")
                     if Path(p).exists()), None))


def setup_tailscale(port: int) -> int:
    """Publish Datasette at /explore on the tailnet hostname the UI uses.

    A path on the existing HTTPS listener rather than a second port: one
    hostname, one certificate, and the UI's own base URL can be reused to build
    a link that works from a phone.
    """
    exe = tailscale_exe()
    if not exe:
        print("tailscale CLI not found; install Tailscale or expose "
              "http://127.0.0.1:%d yourself." % port, file=sys.stderr)
        return 1
    cmd = [exe, "serve", "--bg", "--https=443", f"--set-path={BASE_PATH}",
           f"http://127.0.0.1:{port}"]
    print("  " + " ".join(cmd))
    rc = subprocess.call(cmd)
    if rc == 0:
        subprocess.call([exe, "serve", "status"])
        print(f"\n  Datasette is now at <your-box>.ts.net{BASE_PATH}")
        print("  The /health page's link will point there.")
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--host", default="127.0.0.1",
                    help="localhost by default; Datasette has no auth of its "
                         "own, so expose it via Tailscale rather than binding "
                         "it wide")
    ap.add_argument("--base-url", default=BASE_PATH + "/",
                    help="path it is proxied under. Must match --set-path, or "
                         "every link Datasette renders points at the UI "
                         "instead of itself")
    ap.add_argument("--setup-tailscale", action="store_true",
                    help="publish it at /explore on the tailnet, once")
    a = ap.parse_args()

    if a.setup_tailscale:
        return setup_tailscale(a.port)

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
    if a.base_url:
        # Datasette builds absolute links from its own root. Proxied under a
        # path without knowing it, every link it renders points at / -- which
        # here is the UI -- and the first click leaves the app.
        cmd += ["--setting", "base_url", a.base_url]
    if CONFIG.exists():
        cmd += ["--metadata", str(CONFIG)]

    print(f"  archive:  {db.DB_PATH}  ({db.db_mb()} MB)")
    print(f"  local:    http://{a.host}:{a.port}{a.base_url}board/graded_legs")
    if a.host == "127.0.0.1":
        print(f"\n  Localhost only. To reach it from a phone, once:")
        print(f"    python -m run.explore --setup-tailscale")
    print()
    try:
        return subprocess.call(cmd)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
