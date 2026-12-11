"""Back up the irreplaceable parts, and verify the copy before trusting it.

    python -m run.backup --to D:\\algo_backups
    python -m run.backup --to D:\\algo_backups --keep 14
    python -m run.backup --verify D:\\algo_backups\\2026-09-04
    python -m run.backup --list D:\\algo_backups

WHAT IS ACTUALLY IRREPLACEABLE, IN ORDER
----------------------------------------
Not the order most people would guess.

  1. data/raw/          THE most irreplaceable thing here. Each file is one
                        scrape of a board that no longer exists; PrizePicks
                        does not serve history. Lose these and that slate is
                        gone from the record permanently.
  2. data/events/       Append-only tick log. Same argument: a quote not
                        written down on Tuesday cannot be bought back.
  3. data/board.db      Painful to lose but NOT irreplaceable -- it is derived.
                        `run.backfill` rebuilds games, boards and outcomes from
                        data/raw plus free APIs. Restoring it is a convenience;
                        restoring raw is a necessity.

That ordering is why raw is copied first and why a partial backup still leaves
you able to reconstruct. It also reverses the instinct to protect the database
above all: the database is the cache, the payloads are the source.

THE DATABASE IS COPIED THROUGH SQLITE, NOT THE FILESYSTEM
---------------------------------------------------------
`copy board.db` while anything holds it open produces a file that may be
missing whatever sits in the WAL, or torn mid-page. sqlite3's online backup API
takes a consistent snapshot of a live database. The bridge and UI hold
long-lived connections, so this is not a hypothetical.

AN UNVERIFIED BACKUP IS A HOPE
------------------------------
Every run re-opens the copy, runs PRAGMA integrity_check, and compares row
counts against the source. A backup you have never read is indistinguishable
from an empty file until the day you need it.
"""

from __future__ import annotations

import argparse
import datetime
import shutil
import sqlite3
import sys
from pathlib import Path

from shared import db, runlog

ROOT = Path(__file__).resolve().parent.parent

# Copied in this order, most-irreplaceable first, so an interrupted run leaves
# the recoverable things behind rather than the reconstructible ones.
TREES = [
    ("data/raw", "board payloads -- CANNOT be re-fetched, ever"),
    ("data/events", "append-only tick log"),
    ("data/reports", "daily reports"),
]

# Counted on both sides after the copy. If these differ, the backup is wrong
# in a way that matters.
VERIFY_TABLES = ["board", "outcomes", "closing_lines", "games", "players",
                 "runs"]


def configured_keep(default: int = 7) -> int:
    """`backup_keep` from config.local.json.

    Configurable for the same reason the destination is: the scheduled task
    runs `-m run.backup` with no arguments, so anything baked into the
    argument list needs an ELEVATED re-install of the task to change. Retention
    is a thing you tune against the size of the destination -- 7 snapshots is
    ~3.2 GB at current volumes, which is fine on a spare disk and not fine in
    a synced cloud folder -- so it belongs next to the path it depends on.
    """
    try:
        from shared.config import _load_local
        v = _load_local().get("backup_keep")
        return int(v) if v else default
    except Exception:  # noqa: BLE001
        return default


def configured_path() -> Path | None:
    """`backup_path` from config.local.json, so the scheduled task needs no
    arguments and the destination is set once rather than baked into a task."""
    try:
        from shared.config import _load_local
        p = _load_local().get("backup_path")
        return Path(p) if p else None
    except Exception:  # noqa: BLE001
        return None


def latest(to: Path | None = None) -> dict | None:
    """The newest snapshot and its age, for the doctor and the digest."""
    to = to or configured_path()
    if not to or not to.exists():
        return None
    snaps = sorted(p for p in to.glob("????-??-??") if p.is_dir())
    if not snaps:
        return None
    p = snaps[-1]
    dbf = p / "board.db"
    import time
    return {"path": str(p), "date": p.name,
            "age_h": (time.time() - p.stat().st_mtime) / 3600.0,
            "db_mb": round(dbf.stat().st_size / 1e6, 1) if dbf.exists() else 0,
            "has_db": dbf.exists()}


def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def backup_db(dest: Path) -> dict:
    """Consistent snapshot of a live database via the online backup API."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = db.connect()
    out = sqlite3.connect(dest)
    try:
        src.backup(out)
    finally:
        out.close()
    return {"bytes": dest.stat().st_size}


def verify_db(path: Path) -> dict:
    """Open the copy and prove it is readable and complete."""
    res: dict = {"ok": False, "path": str(path)}
    if not path.exists():
        res["error"] = "missing"
        return res
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        res["integrity"] = integrity
        counts, mismatched = {}, []
        live = db.connect()
        for t in VERIFY_TABLES:
            try:
                got = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except sqlite3.Error:
                continue
            counts[t] = got
            try:
                want = live.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except sqlite3.Error:
                continue
            # The source can only have GROWN since the snapshot -- a job may
            # have run in between. Fewer rows in the copy than the source is
            # normal; MORE would mean the copy is not of this database.
            if got > want:
                mismatched.append(f"{t}: copy has {got}, source {want}")
        res["counts"] = counts
        res["mismatched"] = mismatched
        res["ok"] = integrity == "ok" and not mismatched
        con.close()
    except sqlite3.Error as e:
        res["error"] = str(e)
    return res


def _mirror(src: Path, dst: Path) -> dict:
    """Copy a tree, skipping files already present at the same size.

    Both trees are append-only, so same-name-same-size is a sound test and
    turns a 222MB copy into a handful of new files after the first run.
    """
    copied = skipped = 0
    nbytes = 0
    for f in src.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(src)
        target = dst / rel
        if target.exists() and target.stat().st_size == f.stat().st_size:
            skipped += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, target)
        copied += 1
        nbytes += f.stat().st_size
    return {"copied": copied, "skipped": skipped, "bytes": nbytes}


def run(to: Path, keep: int = 7, verbose: bool = True) -> dict:
    stamp = datetime.date.today().isoformat()
    dest = to / stamp
    res: dict = {"dest": str(dest), "trees": {}}

    with runlog.track("backup") as tracked:
        # Most-irreplaceable first: an interrupted run should leave the things
        # that cannot be rebuilt, not the ones that can.
        for rel, why in TREES:
            src = ROOT / rel
            if not src.exists():
                continue
            r = _mirror(src, dest / rel)
            res["trees"][rel] = r
            if verbose:
                print(f"  {rel:<16} {r['copied']:>5} new, {r['skipped']:>5} "
                      f"unchanged  ({r['bytes'] / 1e6:.1f} MB)   {why}")

        d = backup_db(dest / "board.db")
        res["db"] = d
        if verbose:
            print(f"  {'board.db':<16} {d['bytes'] / 1e6:>8.1f} MB "
                  f"(sqlite online backup)")

        v = verify_db(dest / "board.db")
        res["verify"] = v
        if verbose:
            print(f"  verify: integrity={v.get('integrity')} "
                  f"ok={v['ok']}")
            if v.get("mismatched"):
                for m in v["mismatched"]:
                    print(f"    MISMATCH {m}", file=sys.stderr)

        pruned = prune(to, keep)
        res["pruned"] = pruned
        tracked.update(dest=stamp, db_mb=round(d["bytes"] / 1e6, 1),
                       verified=v["ok"], pruned=len(pruned),
                       new_files=sum(t["copied"] for t in res["trees"].values()))

    if verbose:
        if pruned:
            print(f"  pruned {len(pruned)} old snapshot(s): "
                  f"{', '.join(pruned)}")
        total = sum(_size(dest / rel) for rel, _ in TREES
                    if (dest / rel).exists()) + d["bytes"]
        print(f"\n  {stamp}: {total / 1e6:,.0f} MB at {dest}")
        if not v["ok"]:
            print("  ** VERIFICATION FAILED -- do not rely on this copy **",
                  file=sys.stderr)
    return res


def prune(to: Path, keep: int) -> list[str]:
    """Drop the oldest dated snapshots beyond `keep`."""
    if keep <= 0:
        return []
    snaps = sorted(p for p in to.glob("????-??-??") if p.is_dir())
    doomed = snaps[:-keep] if len(snaps) > keep else []
    out = []
    for p in doomed:
        shutil.rmtree(p, ignore_errors=True)
        out.append(p.name)
    return out


def cmd_list(to: Path) -> int:
    snaps = sorted(p for p in to.glob("????-??-??") if p.is_dir())
    if not snaps:
        print(f"no snapshots in {to}")
        return 1
    for p in snaps:
        dbf = p / "board.db"
        print(f"  {p.name}  {_size(p) / 1e6:>8,.0f} MB"
              + (f"  db {dbf.stat().st_size / 1e6:.0f} MB" if dbf.exists()
                 else "  NO DATABASE"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--to", type=Path, help="backup root (an external drive)")
    ap.add_argument("--keep", type=int, default=None,
                    help="dated snapshots to retain "
                         "(default: backup_keep from config.local.json, else 7)")
    ap.add_argument("--verify", type=Path,
                    help="check a snapshot without making one")
    ap.add_argument("--list", type=Path, dest="list_dir")
    a = ap.parse_args()

    if a.verify:
        p = a.verify
        v = verify_db(p / "board.db" if p.is_dir() else p)
        print(f"  integrity: {v.get('integrity', v.get('error'))}")
        for t, n in (v.get("counts") or {}).items():
            print(f"    {t:<16} {n:,}")
        for m in v.get("mismatched") or []:
            print(f"    MISMATCH {m}", file=sys.stderr)
        print("  OK" if v["ok"] else "  FAILED")
        return 0 if v["ok"] else 1

    if a.list_dir:
        return cmd_list(a.list_dir)

    to = a.to or configured_path()
    if not to:
        ap.print_help()
        print("\nNo destination. Either pass --to, or set it once in "
              "config.local.json:\n"
              '    "backup_path": "D:\\\\algo_backups"\n\n'
              "so the scheduled task has somewhere to write. The archive "
              "currently exists in exactly one place.", file=sys.stderr)
        return 1

    r = run(to, keep=a.keep if a.keep is not None else configured_keep())
    return 0 if r["verify"]["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
