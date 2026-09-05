"""Launch Grafana over the archive.

    python -m run.dashboards                 # http://127.0.0.1:3000
    python -m run.dashboards --setup-tailscale
    python -m run.dashboards --install       # fetch Grafana + the SQLite plugin

WHY GRAFANA AND NOT A HAND-WRITTEN CHART
-----------------------------------------
The same argument that retired the hand-rolled /analytics page. Trend charts
with thresholds, shared time ranges, zoom, annotations and alert rules are a
solved problem, and the solved version is free.

WHY NOT PROMETHEUS UNDERNEATH IT
--------------------------------
Prometheus answers "dozens of services, millions of series, service
discovery". Here there is one box, one SQLite file and sixteen numbers.
frser-sqlite-datasource reads board.db directly -- no exporter, no scrape
endpoint, no second database to keep in sync, and the same file Datasette,
DuckDB and run.query already read. WAL mode is exactly what makes a concurrent
reader safe while the jobs write.

PORTABLE, NOT INSTALLED
-----------------------
The MSI wants elevation, which an unattended session cannot give it. The
official zip needs neither admin nor a Windows service: it unpacks into
.tools/ (gitignored) and runs as a scheduled task alongside the bridge, the UI
and Datasette. It also means the whole thing moves with the migration bundle.

PROVISIONED FROM DISK
---------------------
The datasource and dashboards come from deploy/grafana/, so they live in git,
survive a reinstall and travel to the new box. A dashboard clicked together in
the UI exists only in Grafana's own database, which is in neither the backup
nor the migration bundle.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / ".tools" / "grafana"
PROVISIONING = ROOT / "deploy" / "grafana" / "provisioning"
PLUGINS = TOOLS / "plugins"
DATA = TOOLS / "data"
LOGS = TOOLS / "logs"

GRAFANA_VERSION = "12.0.2"
ZIP_URL = (f"https://dl.grafana.com/oss/release/"
           f"grafana-{GRAFANA_VERSION}.windows-amd64.zip")
BASE_PATH = "/grafana"
PORT = 3000


def home() -> Path | None:
    if not TOOLS.exists():
        return None
    return next((p for p in TOOLS.iterdir()
                 if p.is_dir() and p.name.startswith("grafana-")), None)


def install() -> int:
    """Fetch the portable build and the SQLite plugin. No admin required."""
    import io
    import urllib.request
    import zipfile

    TOOLS.mkdir(parents=True, exist_ok=True)
    if home() is None:
        print(f"  downloading {ZIP_URL}")
        with urllib.request.urlopen(ZIP_URL, timeout=900) as r:
            blob = r.read()
        print(f"  {len(blob) / 1e6:.0f} MB, extracting")
        zipfile.ZipFile(io.BytesIO(blob)).extractall(TOOLS)
    h = home()
    if h is None:
        print("  extraction produced no grafana-* directory", file=sys.stderr)
        return 1
    PLUGINS.mkdir(parents=True, exist_ok=True)
    print("  installing frser-sqlite-datasource")
    rc = subprocess.call(
        [str(h / "bin" / "grafana.exe"), "cli", "--homepath", str(h),
         "--pluginsDir", str(PLUGINS), "plugins", "install",
         "frser-sqlite-datasource"])
    print(f"  grafana home: {h}")
    return rc


def root_url(port: int = PORT) -> str:
    """The URL a browser actually reaches Grafana on.

    Read from `ui_base_url` in config.local.json -- the same value the UI uses
    to build its own links -- so this is not hardcoded per machine and follows
    the pipeline to the new box.
    """
    try:
        from shared.config import _load_local
        base = (_load_local().get("ui_base_url") or "").rstrip("/")
    except Exception:  # noqa: BLE001
        base = ""
    if base:
        return f"{base}{BASE_PATH}/"
    return f"http://127.0.0.1:{port}{BASE_PATH}/"


def tailscale_exe() -> str | None:
    import shutil
    return (shutil.which("tailscale")
            or next((p for p in (r"C:\Program Files\Tailscale\tailscale.exe",
                                 r"C:\Program Files (x86)\Tailscale\tailscale.exe")
                     if Path(p).exists()), None))


def setup_tailscale(port: int) -> int:
    """Publish at /grafana on the tailnet hostname the UI already uses."""
    exe = tailscale_exe()
    if not exe:
        print("tailscale CLI not found.", file=sys.stderr)
        return 1
    cmd = [exe, "serve", "--bg", "--https=443", f"--set-path={BASE_PATH}",
           f"http://127.0.0.1:{port}"]
    print("  " + " ".join(cmd))
    rc = subprocess.call(cmd)
    if rc == 0:
        subprocess.call([exe, "serve", "status"])
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--setup-tailscale", action="store_true")
    a = ap.parse_args()

    if a.install:
        return install()
    if a.setup_tailscale:
        return setup_tailscale(a.port)

    h = home()
    if h is None:
        print("Grafana is not installed. Run:  python -m run.dashboards "
              "--install", file=sys.stderr)
        return 1

    for d in (PLUGINS, DATA, LOGS):
        d.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env.update({
        "GF_PATHS_PROVISIONING": str(PROVISIONING),
        "GF_PATHS_PLUGINS": str(PLUGINS),
        "GF_PATHS_DATA": str(DATA),
        "GF_PATHS_LOGS": str(LOGS),
        # Localhost only. Grafana has a login, but the archive is not something
        # to expose on a LAN behind a default password -- it goes through the
        # same Tailscale hostname as everything else.
        "GF_SERVER_HTTP_ADDR": "127.0.0.1",
        "GF_SERVER_HTTP_PORT": str(a.port),
        # THE EXTERNAL URL, not a template.
        #
        # Grafana builds redirects from root_url. Left as
        # %(protocol)s://%(domain)s it resolves to http://localhost -- correct
        # on the box and a 301 REDIRECT LOOP through the proxy, because
        # Tailscale terminates TLS and the scheme and host Grafana believes it
        # has are both wrong. /grafana/api/health survived (no redirect) while
        # every page 301'd forever, which made it look like a routing problem
        # rather than a configuration one.
        "GF_SERVER_ROOT_URL": root_url(),
        # FALSE, which is the opposite of what the name suggests.
        #
        # `tailscale serve --set-path=/grafana` STRIPS the prefix before
        # proxying, so Grafana receives "/". With serve_from_sub_path=true it
        # then redirects "/" to "/grafana/", the browser asks for that,
        # tailscale strips it again, and the result is an infinite
        # self-redirect: /grafana/ -> /grafana/ -> /grafana/.
        #
        # False means "serve at root, but BUILD links from root_url" -- which
        # is exactly the shape a stripping proxy needs, and the same reason
        # Datasette's base_url works here.
        "GF_SERVER_SERVE_FROM_SUB_PATH": "false",
        # One box, one user. An anonymous viewer behind Tailscale beats a
        # forgotten admin password behind Tailscale.
        "GF_AUTH_ANONYMOUS_ENABLED": "true",
        "GF_AUTH_ANONYMOUS_ORG_ROLE": "Editor",
        "GF_AUTH_BASIC_ENABLED": "true",
        "GF_ANALYTICS_REPORTING_ENABLED": "false",
        "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
        "GF_NEWS_NEWS_FEED_ENABLED": "false",
    })

    print(f"  grafana:  {h}")
    for uid, what in (("algo-pipeline", "is the pipeline working"),
                      ("algo-betting", "what the placed entries did"),
                      ("algo-model", "is any of it any good")):
        print(f"  local:    http://127.0.0.1:{a.port}{BASE_PATH}/d/{uid}"
              f"   ({what})")
    print(f"  provisioning: {PROVISIONING}")
    print()
    try:
        return subprocess.call(
            [str(h / "bin" / "grafana.exe"), "server", "--homepath", str(h)],
            env=env, cwd=str(h))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
