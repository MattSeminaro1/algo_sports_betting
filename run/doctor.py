"""Verify this install is actually ready to run. Exits non-zero if it is not.

    python -m run.doctor
    python -m run.doctor --verbose

Written for the day the box arrives. A fresh machine fails in ways that all
look the same from the outside -- the 5PM task exits 0, the report says "no
edge today", and nothing tells you the browser profile never came across. Every
check below is something that has actually gone wrong here, or that would fail
silently if it did.

Each check reports PASS, WARN or FAIL:

    FAIL  the pipeline cannot work until this is fixed
    WARN  it will run, but something is degraded or unverifiable
    PASS  checked and good

WARN is used deliberately rather than folded into either neighbour. "The
scheduled tasks are not registered" is not a broken install -- it is an install
that will simply never run, which is worse than broken because it looks fine.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import io
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# What the scheduler's `Last Result` codes mean. Shared with run.watchdog, which
# reads the same field -- the two disagreed about it in both directions at once.
from run import taskcodes

ROOT = Path(__file__).resolve().parent.parent

OK, WARN, FAIL = "PASS", "WARN", "FAIL"


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""
    fix: str = ""


def _c(name, ok, detail="", fix="", warn_only=False):
    return Check(name, OK if ok else (WARN if warn_only else FAIL), detail, fix)


# ---------- environment ----------

def check_python() -> Check:
    v = sys.version_info
    return _c("python", v >= (3, 11),
              f"{v.major}.{v.minor}.{v.micro}",
              "install Python 3.11+ and rebuild the venv")


# The modules actually imported at runtime, verified against the tree rather
# than guessed. Note `requests` is NOT here: every HTTP call in this project
# goes through curl_cffi.requests, which impersonates a browser's TLS
# fingerprint -- the plain library would be refused by the same bot protection
# the scraper exists to get past.
RUNTIME_MODULES = ["playwright", "curl_cffi", "websockets", "cryptography",
                   "segno"]


def check_packages() -> Check:
    missing = []
    for m in RUNTIME_MODULES:
        try:
            __import__(m)
        except ImportError:
            missing.append(m)
    return _c("packages", not missing,
              f"{len(RUNTIME_MODULES)} runtime modules present"
              if not missing else f"missing: {', '.join(missing)}",
              r".\.venv\Scripts\pip install -r requirements.txt")


def check_locked_versions() -> Check:
    """Does this machine match the install that has been passing the bot check?

    Only Playwright and curl_cffi are treated as significant. Both shape the
    TLS and browser fingerprint DataDome judges, so a version drift there
    changes the exact variable a migration is trying to hold constant -- and
    it would surface as an unexplained 403 weeks later, blamed on anything but
    a pip resolution.
    """
    lock = ROOT / "requirements.lock.txt"
    if not lock.exists():
        return Check("locked versions", WARN, "no requirements.lock.txt",
                     "generate one: .\\.venv\\Scripts\\pip freeze > "
                     "requirements.lock.txt")
    from importlib.metadata import PackageNotFoundError, version

    watch = {"playwright", "curl_cffi", "curl-cffi"}
    drift = []
    for line in lock.read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if "==" not in line:
            continue
        name, want = line.split("==", 1)
        if name.lower() not in watch:
            continue
        try:
            got = version(name)
        except PackageNotFoundError:
            drift.append(f"{name}: MISSING (locked {want})")
            continue
        if got != want:
            drift.append(f"{name}: {got} installed, {want} locked")
    return _c("locked versions", not drift,
              "fingerprint-relevant packages match the lock" if not drift
              else "; ".join(drift),
              r".\.venv\Scripts\pip install -r requirements.lock.txt",
              warn_only=True)


def check_optional_packages() -> Check:
    """Both degrade to a reduced feature rather than a failure.

    pyarrow: eventlog.compact() returns [] without it, and the gzip path in
    run.compact_events does the space-saving work anyway (14.5x measured).

    duckdb: `run.query --events` is the only way to read the gzipped event-log
    partitions -- SQLite cannot open them at all -- so its absence costs the
    tick-history half of the analytics layer.
    """
    have, missing = [], []
    for mod, cost in (("pyarrow", "Parquet compaction"),
                      ("duckdb", "event-log queries")):
        try:
            __import__(mod)
            have.append(mod)
        except ImportError:
            missing.append(f"{mod} ({cost})")
    return Check("optional packages", OK,
                 (", ".join(have) or "none")
                 + (f"; absent: {', '.join(missing)}" if missing else ""),
                 r".\.venv\Scripts\pip install -r requirements.lock.txt"
                 if missing else "")


def check_playwright_browser() -> Check:
    """`pip install playwright` does not install the browsers. A fresh venv
    passes the import check and then fails at the first scrape with a message
    about a missing executable that says nothing about this step."""
    cache = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    installed = cache.exists() and any(cache.iterdir())
    return _c("playwright browsers", installed,
              str(cache) if installed else "not installed",
              r".\.venv\Scripts\python -m playwright install chromium",
              warn_only=True)


def check_disk() -> Check:
    free = shutil.disk_usage(ROOT).free / 1e9
    return _c("disk space", free >= 20, f"{free:.1f} GB free",
              "the event log grows ~0.2-0.5 GB/day compacted; keep 20GB+",
              warn_only=free >= 5)


def check_timezone() -> Check:
    """The batch, the slate cutoff and the schedule all assume US Central."""
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo("America/Chicago")
        tzdata = True
    except Exception:  # noqa: BLE001
        tzdata = False
    off = -time_offset_hours()
    return _c("timezone", tzdata and 4 <= off <= 7,
              f"UTC-{off:.0f}, tzdata {'present' if tzdata else 'MISSING'}",
              "set the machine to US Central; daily.py falls back to a fixed "
              "UTC-5 without tzdata, which is wrong half the year",
              warn_only=True)


def time_offset_hours() -> float:
    now = datetime.datetime.now().astimezone()
    return (now.utcoffset() or datetime.timedelta()).total_seconds() / 3600


# ---------- secrets ----------

REQUIRED_KEYS = ["parlay_api_key", "ntfy_topic"]
OPTIONAL_KEYS = ["odds_api_key", "kalshi_key_id", "kalshi_private_key_path",
                 "ntfy_command_topic", "ntfy_command_secret", "ui_base_url"]


def check_config() -> Check:
    p = ROOT / "config.local.json"
    if not p.exists():
        return Check("config.local.json", FAIL, "missing",
                     "restore it from the migration bundle -- it is gitignored "
                     "and a git clone will NOT bring it")
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return Check("config.local.json", FAIL, f"unparseable: {e}", "fix the JSON")
    missing = [k for k in REQUIRED_KEYS if not cfg.get(k)]
    have_opt = [k for k in OPTIONAL_KEYS if cfg.get(k)]
    return _c("config.local.json", not missing,
              f"{len(cfg)} keys ({len(have_opt)} optional present)"
              if not missing else f"missing required: {', '.join(missing)}",
              "restore from the migration bundle")


def check_private_key() -> Check:
    """config names a .pem by path; it lives outside the tree and is the single
    easiest thing to leave behind on a migration."""
    p = ROOT / "config.local.json"
    if not p.exists():
        return Check("kalshi key", WARN, "no config to check", "")
    try:
        path = json.loads(p.read_text(encoding="utf-8")).get("kalshi_private_key_path")
    except json.JSONDecodeError:
        return Check("kalshi key", WARN, "config unreadable", "")
    if not path:
        return Check("kalshi key", OK, "not configured (fine -- Kalshi is optional)")
    full = Path(path) if Path(path).is_absolute() else ROOT / path
    return _c("kalshi key", full.exists(),
              str(path) + ("" if full.exists() else "  <- NOT FOUND"),
              "copy it from the migration bundle's secrets/ folder",
              warn_only=True)


# ---------- the scraper's one hard dependency ----------

def check_chrome() -> Check:
    """Playwright is launched with channel='chrome' -- REAL Chrome, not the
    bundled Chromium. DataDome fails a bundled browser."""
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    found = next((c for c in candidates if c.exists()), None)
    return _c("Google Chrome", found is not None,
              str(found) if found else "not found",
              "install Chrome -- the scraper launches channel='chrome' and "
              "DataDome fails Playwright's bundled Chromium")


def check_browser_profile() -> Check:
    """The profile IS the authentication. There is no password anywhere in this
    project: the scraper reuses a Chrome profile a human logged in once, and
    the in-page fetch carries its cookies.

    Months of DataDome trust live here too, so a missing profile is not just
    'log in again' -- it is starting the trust score from zero, on a new
    machine, which is when DataDome is least forgiving.
    """
    p = ROOT / ".browser_profile"
    if not p.exists():
        return Check("browser profile", FAIL, "missing",
                     "restore .browser_profile from the migration bundle, then "
                     "open the app once by hand to confirm it is still signed in")
    cookies = list(p.rglob("Cookies")) + list(p.rglob("Network/Cookies"))
    n = sum(1 for _ in p.rglob("*") if _.is_file())
    if not cookies:
        return Check("browser profile", WARN,
                     f"{n} files but no cookie store",
                     "open the profile in Chrome and sign in to PrizePicks once")
    mb = sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 1e6
    return _c("browser profile", True, f"{n} files, {mb:.0f} MB, cookie store present")


# ---------- the archive ----------

def check_database() -> Check:
    from shared import db

    if not db.DB_PATH.exists():
        return Check("board.db", WARN, "absent -- will be created empty",
                     "restore data/board.db from the bundle, or accept an "
                     "empty archive and rebuild with: python -m run.backfill")
    con = db.connect()
    have = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    need = {"board", "games", "players", "outcomes", "closing_lines"}
    missing = need - have
    return _c("board.db", not missing,
              f"{db.db_mb()} MB, {len(have)} tables"
              if not missing else f"missing tables: {', '.join(sorted(missing))}",
              "import the store modules once to apply schemas, or restore the "
              "database from the bundle")


def check_archive() -> Check:
    """Did the migration actually bring the data, or just an empty schema?"""
    try:
        from shared import identity, linestore, outcomestore
        o, i, l = outcomestore.stats(), identity.stats(), linestore.stats()
        legs = len(outcomestore.graded_legs(limit=2_000_000))
    except Exception as e:  # noqa: BLE001
        return Check("archive", FAIL, f"{type(e).__name__}: {e}", "")
    detail = (f"{legs:,} graded legs | {o['outcomes']:,} outcomes | "
              f"{i['games']} games | {l['lines']:,} closing lines")
    return _c("archive", legs > 0, detail,
              "empty -- rebuild from raw payloads: python -m run.backfill",
              warn_only=True)


def check_payout_table() -> Check:
    """Is the multiplier every EV is computed with the one being quoted?

    Cheap to check and expensive to get wrong: EV is (p x M) - 1, so an M that
    is 7% high moves every recommendation 7 points in the flattering
    direction, all at once, silently.
    """
    try:
        from shared import payoutaudit
        s = payoutaudit.summary()
    except Exception as e:  # noqa: BLE001
        return Check("payout table", FAIL, f"{type(e).__name__}: {e}", "")
    if not s["n"]:
        return Check("payout table", WARN, s["verdict"],
                     "place a few more entries, or fetch the account: "
                     "python -m prediction.pp_account")
    from batch_pickem.payouts import POWER_MULT
    unverified = [n for n in sorted(POWER_MULT)
                  if n >= 2 and not payoutaudit.corroboration(n)["corroborated"]]
    detail = (f"{s['n']} quoted entries | exact on {s['exact_share']:.0%} | "
              f"EV off by {s['ev_points']:+.1%} "
              f"(worst {s['worst_size']}-pick {s['worst_points']:+.1%})")
    if unverified:
        # Not a failure -- an unplayed size has no quotes and cannot. Worth
        # stating because those multipliers are published guesses, and the
        # published table is wrong on the sizes that CAN be checked.
        detail += (" | never quoted, priced from the published table: "
                   + ", ".join(f"{n}-pick" for n in unverified))
    # Conservative is survivable; optimistic is how a losing board looks
    # playable. Only the flattering direction warns.
    return _c("payout table", s["ev_points"] <= 0.02, detail,
              "POWER_MULT prices a bigger payout than the app quoted -- "
              "see shared/payoutaudit.py and /performance",
              warn_only=True)


def check_calibration_coverage() -> Check:
    """Can the model be measured yet, and if not, is it because of a break?

    Distinct from check_archive, which asks whether data arrived. This asks
    whether the two halves that have to MEET -- a book's closing number and the
    result it was predicting -- actually do. They can each look healthy while
    joining to nothing, and every calibration figure downstream then reports
    confidently on an empty set.
    """
    try:
        from shared import calibration
        cov = calibration.coverage()                       # pooled
        std = calibration.coverage("standard")             # what gets bet
    except Exception as e:  # noqa: BLE001
        return Check("calibration", FAIL, f"{type(e).__name__}: {e}", "")
    # Both, because the pooled number is the reassuring one and the standard
    # number is the true one: the sample is ~72% demon, and the engine prices
    # standard legs.
    detail = (f"{cov['legs']:,} line-matched legs across {cov['games']} game(s)"
              f" | standard only: {std['legs']:,} legs / {std['games']} game(s)"
              + ("" if std["trusted"]
                 else f" -- {std['games_needed']} short of "
                      f"{std['min_games']}, descriptive only"))
    # Not a failure: a young archive is the normal state here and the overlap
    # grows about a slate a day. Zero IS worth a warning, because zero is what
    # a broken join looks like from every other angle.
    return _c("calibration", cov["legs"] > 0, detail, cov["why"],
              warn_only=True)


def check_streams() -> Check:
    """Is each event-log venue writing as often as its driver should?

    Distinct from check_services, which probes PORTS. A feed can be bound and
    accepting connections while producing nothing -- listening is not working,
    and the port check would call that healthy.

    Per venue, and against each venue's OWN cadence. One threshold for all of
    them was wrong in both directions: 30-minute polls look dead under a
    stream's expectation, and a WebSocket that should write every few seconds
    looks fine an hour after it died.

    An UNSUPERVISED venue is reported apart from the fault: nothing starts it,
    so its silence is a configuration gap rather than a failure, and raising it
    hourly as a fault is how a check teaches you to skip past it. parlayapi was
    the standing example until 2026-09-07, when "algo - stream" began
    supervising it -- it is now held to its cadence like any other feed.
    """
    try:
        from shared import eventlog
        venues = eventlog.venue_freshness()
    except Exception as e:  # noqa: BLE001
        return Check("streams", FAIL, f"{type(e).__name__}: {e}", "")
    if not venues:
        return Check("streams", WARN, "no event-log partitions yet",
                     "nothing has collected; start the collector")

    def age(v) -> str:
        # A venue whose partitions hold nothing readable has an infinite age,
        # and "infh" is not a reading anyone can act on.
        return "unreadable" if not v.get("readable", True) else f"{v['age_h']:.1f}h"

    supervised = [v for v in venues if v["supervised"]]
    late = [v for v in supervised if v["late"]]
    idle = [v for v in venues if not v["supervised"]]

    detail = f"{len(supervised) - len(late)}/{len(supervised)} supervised on cadence"
    if late:
        detail += " -- late: " + ", ".join(
            f"{v['venue']} {age(v)}" for v in late)
    if idle:
        detail += " -- unsupervised: " + ", ".join(
            f"{v['venue']} {age(v)}" for v in idle)
    return _c("streams", not late, detail,
              "a supervised venue past twice its interval is a dead feed; "
              "check its scheduled task",
              warn_only=True)


# A sweep runs every 30 minutes, so two missed sweeps is the same "one miss is
# a transient" rule the collectors get.
METRICS_STALE_H = 1.0


def check_metrics_writable() -> Check:
    """Is the measuring system itself still recording?

    Every OTHER check reads a number. This one asks whether the numbers are
    still being written, which nothing else can tell you: a series that
    stopped updating and a series that has not changed are identical
    downstream, and Grafana's panels are "ORDER BY ts DESC LIMIT 1" with no
    time bound, so they serve the last good value indefinitely.

    That is not hypothetical. On 2026-09-05 a connection held the write lock
    for 45 minutes; sample_all computed all 27 series and stored none, the
    failure was swallowed by a bare `except`, and every dashboard stayed
    green. Reads were unaffected throughout, which is precisely why nothing
    looked wrong.

    A write PROBE, not just an age reading: an age can be fresh a moment
    before the lock is taken, and the question here is whether the next sweep
    will land, not whether the last one did.
    """
    blocked = ("a writer is holding the lock; sampling stores nothing and "
               "every dashboard is frozen on its last good value. Find the "
               "process holding the database open and restart it")

    # The age is read on its OWN connection, read-only. db.connect() applies
    # pending DDL on first use in a process, so it needs the write lock -- and
    # a check whose job is to report that writes are blocked must not be
    # stopped by writes being blocked.
    age = None
    try:
        import sqlite3

        from shared import db
        con = sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute("SELECT MAX(ts) FROM metrics").fetchone()
            if row and row[0] is not None:
                age = time.time() - row[0]
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001
        # A database or table that does not exist yet is a fresh install, not
        # a fault. Only an unreadable EXISTING one is worth reporting.
        if not any(s in str(e).lower() for s in
                   ("no such table", "unable to open database")):
            return Check("metrics writable", FAIL,
                         f"cannot read metrics: {type(e).__name__}: {e}",
                         blocked)

    if age is None:
        return Check("metrics writable", WARN, "no samples recorded yet",
                     "run: python -m run.sample_metrics")

    detail = f"last sample {age/3600:.1f}h ago"
    try:
        from shared import db as _db
        with _db.write_lock:
            c = _db.connect()
            c.execute("DELETE FROM metrics WHERE name = '_doctor_probe'")
            c.commit()
    except Exception as e:  # noqa: BLE001
        return Check("metrics writable", FAIL,
                     f"{detail} -- WRITES BLOCKED: {type(e).__name__}: {e}",
                     blocked)

    return _c("metrics writable", age <= METRICS_STALE_H * 3600, detail,
              "sampling has stopped; the dashboards are showing stale numbers",
              warn_only=True)


# A collector that is CONNECTED and capturing nothing is the failure this
# check exists for. `check_streams` reads the event log per VENUE, and all 34
# subscriptions share the venue "parlayapi" -- so one busy sport masks every
# silent one, and the feed reads healthy while most of it is dark.
STALLED_FRACTION = 0.5


def check_collector() -> Check:
    """Are the collector's own sockets carrying anything?

    Distinct from `check_streams`, which asks whether the VENUE wrote recently.
    Measured 2026-09-07: 16 of 24 sockets producing while cs2 and nba alone
    kept the venue's age at seconds -- the venue check cannot see that, because
    the partition is per venue and the sport is inside the payload.

    Reads what the collector records about ITSELF each stall window, because
    its stdout is not somewhere this can reach.
    """
    try:
        from shared import db as _db
        row = _db.connect().execute(
            "SELECT ts, value FROM metrics WHERE name = 'stream_sports' "
            "ORDER BY ts DESC LIMIT 1").fetchone()
        if row is None:
            return Check("collector", OK, "no windows recorded yet", "")
        stalled = _db.connect().execute(
            "SELECT value FROM metrics WHERE name = 'stream_stalled_sports' "
            "AND ts = ?", (row["ts"],)).fetchone()
    except Exception as e:  # noqa: BLE001
        return Check("collector", WARN, f"{type(e).__name__}: {e}", "")

    total = int(row["value"] or 0)
    dead = int((stalled["value"] if stalled else 0) or 0)
    age_h = (time.time() - float(row["ts"])) / 3600.0
    detail = f"{total - dead}/{total} sockets carrying, last window {age_h:.1f}h ago"
    # A stale window means the collector stopped rolling them, which is its own
    # fault -- the process is gone, or its watcher task died.
    if age_h > 1.0:
        return Check("collector", WARN,
                     detail + " -- STALE, the collector is not reporting",
                     "check 'algo - stream' and data/logs/stream_*.log",
                     )
    return _c("collector", total and dead <= total * STALLED_FRACTION, detail,
              "sockets are connected and capturing nothing -- see "
              "stream_refused.<sport> in metrics, and the collector log",
              warn_only=True)


def check_streams_by_sport() -> Check:
    """Which SOCKET is dead, not just how many.

    check_collector answers "X/Y sockets carrying" for the whole collector,
    which is exactly the aggregate its own docstring warns about: one busy
    sport hides every silent one behind it. This asks per sport, reusing the
    identical rule run.stream already applies before dropping a subscription
    (MIN_ROWS_TO_JUDGE rows of a kind before ruling, and only on EXACTLY
    zero) -- so the doctor and the collector cannot disagree about which
    sport is worth its slot. See run.query --example stream_health for the
    full per-sport breakdown, or v_stream_health in Datasette/Grafana.
    """
    try:
        from run.stream import MIN_ROWS_TO_JUDGE, measured_usefulness, measured_volume
        volume = measured_volume()
        useful = measured_usefulness()
    except Exception as e:  # noqa: BLE001
        return Check("streams by sport", WARN, f"{type(e).__name__}: {e}", "")

    if not volume:
        return Check("streams by sport", OK, "no stream history yet", "")

    # The board FILE's age, not any sport's. A 0% run across every sport at
    # once means the board underneath all of them went stale -- the collector
    # is still matching correctly, there is nothing left worth matching --
    # which no per-sport number below can tell apart from thirty sports
    # failing independently. Same threshold run.watchdog pages on, so this
    # and the phone alert cannot disagree about what counts as stale.
    board_age = None
    try:
        from run.watchdog import BOARD_MAX_H
        from shared import db as _db
        row = _db.connect().execute(
            "SELECT value FROM metrics WHERE name = 'stream_board_age_h' "
            "ORDER BY ts DESC LIMIT 1").fetchone()
        board_age = row[0] if row else None
    except Exception:  # noqa: BLE001 -- context, not the point of this check
        pass

    dead = []
    for sport, allrows in volume.items():
        prows, on = useful.get(sport, (0.0, 0.0))
        if prows >= MIN_ROWS_TO_JUDGE and on == 0:
            dead.append(f"{sport} (no board players)")
        elif prows == 0 and allrows >= MIN_ROWS_TO_JUDGE:
            dead.append(f"{sport} (no player props)")

    detail = f"{len(volume) - len(dead)}/{len(volume)} sport(s) earning their slot"
    if board_age is not None:
        detail += f", board {board_age:.1f}h old"
    board_stale = board_age is not None and board_age > BOARD_MAX_H
    fix = (f"the board itself is {board_age:.1f}h stale (limit {BOARD_MAX_H:.0f}h) "
           f"-- every useful_pct below is measured against names that are that "
           f"old; fix the board, not the streams" if board_stale else
           f"measured useless but still subscribed -- the next refresh should "
           f"drop these on its own: {', '.join(dead[:6])}"
           + (f" (+{len(dead) - 6} more)" if len(dead) > 6 else ""))
    return _c("streams by sport", not dead and not board_stale, detail, fix,
              warn_only=True)


def check_raw_snapshots() -> Check:
    """backfill re-reads these, and a better parser makes them worth MORE
    later -- game_id was only extracted from 2026-09-03. Losing them means the
    archive can never be rebuilt or improved."""
    d = ROOT / "data" / "raw"
    # `.json*`, not `.json`. Snapshots are gzipped as they age, so the plain
    # glob counted 7 of 58 -- and run.backfill had the identical bug, which is
    # what made it silently replay a fraction of the history. A check that
    # under-reports the thing it is reassuring you about is worse than none.
    files = sorted(d.glob("pp_board_*.json*")) if d.exists() else []
    gz = sum(1 for p in files if p.suffix == ".gz")
    detail = f"{len(files)} board payloads ({gz} compressed)"
    return _c("raw snapshots", bool(files), detail,
              "restore data/raw -- backfill cannot rebuild history without it",
              warn_only=True)


# ---------- will it actually run ----------

EXPECTED_TASKS = ["algo - coverage audit 8AM CT", "algo - account batch",
                  "algo - watchdog", "algo - compact events", "algo - sync games",
                  "algo - settle outcomes", "algo - snapshot lines",
                  "algo - digest", "algo - backup", "algo - sample metrics"]


# Jobs that exit non-zero BY DESIGN when they have something to say. The
# watchdog returns 1 when it finds problems, which is a report, not a crash --
# flagging it as a failed task would mean the doctor cries wolf every time the
# watchdog does its job.
#
# This excuses that ONE code and nothing else. Excusing the job wholesale is
# how the hole this check exists to close reopened inside the check itself:
# `algo - watchdog` is registered with the same PT2H limit as every other batch
# job, so if it hangs -- on a ParlayAPI socket, or the SQLite lock that held for
# 45 minutes once -- it is killed at 2h and the skip swallowed that too. The one
# process whose job is to notice silence went silent, and the doctor said 10/10.
_NONZERO_IS_A_REPORT = {"algo - watchdog"}


def check_scheduled_tasks() -> Check:
    """An unregistered task is the worst failure mode here: nothing errors,
    nothing runs, and the install looks healthy right up until you notice the
    archive stopped growing a fortnight ago.

    The second-worst is a task that IS registered and fails every run. This
    check only compared names for weeks, so `schtasks` reporting 15/15
    registered read as healthy while three tasks were sitting on a non-zero
    last result. Registration is necessary and says nothing about whether
    anything worked.
    """
    try:
        out = subprocess.run(["schtasks", "/query", "/fo", "csv", "/v"],
                             capture_output=True, text=True, timeout=60).stdout
    except Exception as e:  # noqa: BLE001
        return Check("scheduled tasks", WARN, f"could not query: {e}", "")

    missing = [t for t in EXPECTED_TASKS if t not in out]
    # Grouped by reason, not one line per task. An outage takes out jobs in
    # BATCHES -- five went down together on 2026-09-07 -- and repeating the
    # same sentence five times buries the one task that failed differently.
    by_reason: dict[str, list[str]] = {}
    try:
        rows = list(csv.DictReader(io.StringIO(out)))
    except Exception:  # noqa: BLE001 -- a parse fault must not hide `missing`
        rows = []
    for row in rows:
        name = (row.get("TaskName") or "").lstrip("\\")
        if name not in EXPECTED_TASKS:
            continue
        try:
            rc = int(row.get("Last Result") or 0)
        except (TypeError, ValueError):
            continue
        # The by-design code only. Anything else from a reporting job -- a kill,
        # a crash -- is still a failure. Skipping on NAME alone hid exactly the
        # outage this check exists to catch, one job over.
        if rc == taskcodes.REPORT and name in _NONZERO_IS_A_REPORT:
            continue
        if rc not in taskcodes.OK:
            by_reason.setdefault(taskcodes.describe(rc), []).append(name)

    failing = [f"{reason}: {', '.join(sorted(set(names)))}"
               for reason, names in sorted(by_reason.items())]

    ok = len(EXPECTED_TASKS) - len(missing)
    detail = f"{ok}/{len(EXPECTED_TASKS)} registered"
    if missing:
        detail += f" -- missing: {', '.join(missing)}"
    if failing:
        detail += f" -- last run FAILED -- {'; '.join(failing)}"
    return _c("scheduled tasks", not missing and not failing, detail,
              r"missing: run .\install_tasks.ps1 from an elevated PowerShell. "
              r"failing: run the job by hand to see the error",
              warn_only=True)


# The long-running pieces, and the port each listens on. These are NOT
# scheduled jobs and their task "Last Result" is misleading: a service already
# up records rc=1 when the scheduler tries to start a SECOND copy and the bind
# fails, which looks like a crash and is the opposite. What matters for a
# service is whether something is listening, so that is what gets checked.
SERVICES = {
    # Was prediction.pickem_bridge.py; replaced 2026-09-15 by BoardLive.Relay
    # (phx/board_live, an Elixir/Bandit process -- this check just probes the
    # port, so which language is listening does not matter to it). UNLIKE the
    # old bridge, BoardLive.Relay does not capture entry_legs -- that specific
    # capability has no replacement, so "up" here no longer implies entry_legs
    # is still growing. See phx/board_live's Docs tab, "BoardLive.Relay"
    # section, for the full list of what did and did not carry over.
    "relay": (8788, "captures live board/account/entry updates from the "
                    "browser extension -- NOT entry_legs, see comment above"),
    "ui": (8789, "the pages"),
    "datasette (explore)": (8790, "ad-hoc SQL over the archive"),
    "grafana (dashboards)": (3000, "the dashboards"),
}


def check_services() -> Check:
    """Is each long-running piece actually accepting connections?

    A TCP connect, not a task state. The relay (8788) is worth knowing about
    for a different reason than it used to be: entry_legs capture has no
    replacement at all now (see the SERVICES comment above), so this check
    can no longer say anything about entry_legs one way or the other --
    finding that out means reading the code, not watching this port.
    """
    import socket

    down = []
    for name, (port, _why) in SERVICES.items():
        s = socket.socket()
        s.settimeout(1.5)
        try:
            s.connect(("127.0.0.1", port))
        except OSError:
            down.append(f"{name}:{port}")
        finally:
            s.close()
    up = len(SERVICES) - len(down)
    return _c("services", not down,
              f"{up}/{len(SERVICES)} listening"
              + ("" if not down else f" -- DOWN: {', '.join(down)}"),
              "start it from Task Scheduler, or run the module by hand to see "
              "why it exits",
              warn_only=True)


# Long-lived modules and the scheduled task that is supposed to own each one.
# Only modules that RUN CONTINUOUSLY belong here: a batch job is expected to
# have no process most of the time, so its absence says nothing.
#
# prediction.pickem_bridge / "algo - bridge" retired 2026-09-15 (superseded by
# BoardLive.Relay, an Elixir/Bandit process this check has no way to name --
# it isn't a `python -m X` module, and its own task is permanently disabled)
# -- see check_orphans' docstring for the real outage that module was the
# subject of; the incident is real history even though the module is gone.
SUPERVISED_MODULES = {
    "prediction.pickem_ui": "algo - ui",
    "run.explore": "algo - explore",
    "run.dashboards": "algo - dashboards",
    # The collector holds websockets and no PORT, so check_services cannot see
    # it at all -- this is the only check that can. It is also the one most
    # worth watching: what it captures cannot be re-fetched at any price, so a
    # task marked Running with nothing behind it loses history silently.
    "run.stream": "algo - stream",
}


def _python_processes() -> list[dict] | None:
    """Running python processes with their command lines, or None if unknown.

    None rather than [] when the query fails: an empty list would read as
    "nothing is running", which is a much stronger claim than "I could not
    look".
    """
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True,
                             timeout=60).stdout.strip()
        if not out:
            return []
        data = json.loads(out)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(data, dict):          # ConvertTo-Json unwraps a single row
        data = [data]
    return [d for d in data if isinstance(d, dict)]


def check_orphans() -> Check:
    """Processes still running for a task that is not running them.

    THIS IS THE OUTAGE THAT HAPPENED. Two prediction.pickem_bridge processes
    from four days earlier were holding a SQLite write transaction, so every
    write in the system failed for 45 minutes -- metrics, run logs, bet
    capture -- while `algo - bridge` sat at State=Ready with rc=1 and every
    other check reported healthy. Reads were unaffected, so nothing looked
    wrong anywhere.

    Nothing was watching for this. check_services probes ports and a bound
    socket says nothing about WHO bound it; check_scheduled_tasks reads Last
    Result, which described a task that had correctly declined to start a
    second copy. The mismatch between the two was the signal, and no check
    compared them.

    Both directions are faults:
      * task idle, processes alive  -- an orphan nothing supervises, which is
        what held the lock;
      * task Running, no processes  -- the scheduler believes it started
        something that is not there.
    """
    try:
        out = subprocess.run(["schtasks", "/query", "/fo", "csv", "/v"],
                             capture_output=True, text=True, timeout=60).stdout
        rows = list(csv.DictReader(io.StringIO(out)))
    except Exception as e:  # noqa: BLE001
        return Check("orphans", WARN, f"could not query tasks: {e}", "")

    state = {}
    for row in rows:
        name = (row.get("TaskName") or "").lstrip("\\")
        if name:
            state.setdefault(name, (row.get("Status") or "").strip())

    procs = _python_processes()
    if procs is None:
        return Check("orphans", WARN, "could not list processes", "")

    orphaned, ghosts = [], []
    for module, task in SUPERVISED_MODULES.items():
        if task not in state:
            continue
        running = [p for p in procs
                   if module in (p.get("CommandLine") or "")]
        supervised = state[task].lower() == "running"
        if running and not supervised:
            orphaned.append(f"{module} ({len(running)} proc) "
                            f"but '{task}' is {state[task]}")
        elif supervised and not running:
            ghosts.append(f"'{task}' is Running but no {module} process")

    detail = f"{len(SUPERVISED_MODULES)} supervised modules"
    if orphaned:
        detail += " -- ORPHANED: " + "; ".join(orphaned)
    if ghosts:
        detail += " -- GHOST: " + "; ".join(ghosts)
    return _c("orphans", not orphaned and not ghosts, detail,
              "an orphan can hold a database write lock and stall every write "
              "in the system while every other check stays green. Stop the "
              "stray processes, then start the task",
              warn_only=True)


BACKUP_MAX_AGE_H = 48.0


def check_backup() -> Check:
    """Does a second copy of the archive exist anywhere?

    Warned rather than failed, because the pipeline runs fine without one --
    right up until the disk does not. data/raw in particular cannot be
    re-fetched from anywhere at any price: each file is a scrape of a board
    that no longer exists.
    """
    from run import backup

    if not backup.configured_path():
        return Check("backup", WARN, "no backup_path configured",
                     'set "backup_path": "D:\\\\algo_backups" in '
                     "config.local.json, then: python -m run.backup")
    latest = backup.latest()
    if not latest:
        return Check("backup", WARN, "configured but never run",
                     "python -m run.backup")
    stale = latest["age_h"] > BACKUP_MAX_AGE_H
    return _c("backup", not stale and latest["has_db"],
              f"{latest['date']}, {latest['age_h']:.0f}h old, "
              f"db {latest['db_mb']} MB",
              "python -m run.backup", warn_only=True)


def check_ui_is_current() -> Check:
    """Is the running UI older than the code it is supposed to be serving?

    The failure this exists for: routes were added, tests passed, the files
    were on disk -- and every new page 404'd, because the long-lived server
    process still held the module it imported two days earlier. Nothing about
    that looks wrong from either side. The code is right and the server is
    running; they are just not the same code.

    Any long-lived Python service has this problem. It is listed as a WARN
    because a stale server still serves everything it knew about at startup.
    """
    import subprocess as sp

    try:
        out = sp.run(["wmic", "process", "where",
                      "name='python.exe'", "get", "ProcessId,CommandLine",
                      "/format:csv"],
                     capture_output=True, text=True, timeout=20).stdout
    except Exception as e:  # noqa: BLE001
        return Check("UI is current", WARN, f"could not inspect: {e}", "")
    if "pickem_ui" not in out:
        return Check("UI is current", WARN, "not running",
                     "Start-ScheduledTask -TaskName 'algo - ui'")

    pids = [int(line.rsplit(",", 1)[-1]) for line in out.splitlines()
            if "pickem_ui" in line and line.rsplit(",", 1)[-1].strip().isdigit()]
    if not pids:
        return Check("UI is current", OK, "running")

    newest_code = max(
        (p.stat().st_mtime for p in
         list((ROOT / "prediction").rglob("*.py"))
         + list((ROOT / "prediction" / "static").rglob("*"))
         + list((ROOT / "shared").rglob("*.py"))
         if p.is_file()), default=0)

    try:
        import datetime as _dt
        started = min(
            _dt.datetime.fromisoformat(
                sp.run(["powershell", "-NoProfile", "-Command",
                        f"(Get-Process -Id {pid}).StartTime.ToString('o')"],
                       capture_output=True, text=True,
                       timeout=20).stdout.strip()).timestamp()
            for pid in pids)
    except Exception as e:  # noqa: BLE001
        return Check("UI is current", WARN, f"could not read start time: {e}", "")

    behind_h = (newest_code - started) / 3600.0
    if behind_h > 0:
        return Check("UI is current", WARN,
                     f"started {behind_h:.1f}h BEFORE the newest code change",
                     "the running process holds the old modules -- restart it: "
                     "Stop-ScheduledTask -TaskName 'algo - ui'; "
                     "Start-ScheduledTask -TaskName 'algo - ui'")
    return Check("UI is current", OK, "running code newer than itself is not "
                                      "possible; it is up to date")


def check_git() -> Check:
    exe = shutil.which("git") or str(ROOT / ".tools/mingit/cmd/git.exe")
    ok = Path(exe).exists() if exe else False
    return _c("git", ok, exe or "not found",
              "the coverage audit commits its own changes and needs git",
              warn_only=True)


CHECKS = (check_python, check_packages, check_locked_versions,
          check_optional_packages,
          check_playwright_browser, check_disk, check_timezone,
          check_config, check_private_key, check_chrome, check_browser_profile,
          check_database, check_archive, check_payout_table,
          check_calibration_coverage, check_streams, check_collector,
          check_streams_by_sport, check_metrics_writable,
          check_raw_snapshots, check_backup,
          check_scheduled_tasks, check_services, check_orphans,
          check_ui_is_current, check_git)


def run_all() -> list[Check]:
    out = []
    for fn in CHECKS:
        try:
            out.append(fn())
        except Exception as e:  # noqa: BLE001 -- one bad check must not hide the rest
            out.append(Check(fn.__name__, FAIL, f"{type(e).__name__}: {e}"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--verbose", action="store_true",
                    help="show the fix line even for passing checks")
    a = ap.parse_args()

    results = run_all()
    mark = {OK: "  ok ", WARN: " WARN", FAIL: " FAIL"}
    print(f"algo_sports_betting doctor -- {ROOT}\n")
    for r in results:
        print(f"{mark[r.status]}  {r.name:<20} {r.detail}")
        if r.fix and (r.status != OK or a.verbose):
            print(f"         -> {r.fix}")

    fails = [r for r in results if r.status == FAIL]
    warns = [r for r in results if r.status == WARN]
    print()
    if fails:
        print(f"{len(fails)} FAILURE(S) -- the pipeline will not work until "
              f"these are fixed.")
    elif warns:
        print(f"No failures. {len(warns)} warning(s) -- it will run, but read "
              f"them.")
    else:
        print("All checks passed. Ready.")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
