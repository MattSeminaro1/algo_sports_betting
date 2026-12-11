"""Gzip finished event-log partitions.

    python -m run.compact_events                 # compress everything before today
    python -m run.compact_events --dry-run       # show what it would do
    python -m run.compact_events --keep-days 7   # leave the last week alone

WHY
---
The event log is the one asset here that money cannot recreate: a quote not
written down on Tuesday cannot be bought back on Wednesday. It is also the only
thing that grows without bound. Measured on a real partition, gzip is **12.9x**,
which decides what hardware this needs:

    at 54 events/s   2.4 GB/day raw  ->  190 MB/day  ->   34 GB / 6 months
    at ~150 events/s 6.6 GB/day raw  ->  512 MB/day  ->   94 GB / 6 months

Without this job those six months are 440 GB and 1.2 TB. With it, a 512GB disk
is generous. This file is worth more than a bigger SSD.

Compressed partitions stay fully queryable: shared/eventlog.open_partition
reads .gz transparently, so replay() and stats() do not care, and DuckDB reads
`data/events/date=*/venue=*/events.jsonl.gz` natively with the hive
partitioning intact.

Parquet (eventlog.compact) is a separate, faster ANALYSIS format and is
derived: it can be rebuilt from these files, so it is a cache rather than an
archive. Gzip is the archive because it preserves the file line for line.

SAFETY
------
The order is write, verify, then delete -- never delete before a byte-for-byte
check of what was written. Deleting a day of history to save 3 MB is the one
outcome not worth any amount of disk.

Three states this must survive:

  * killed after writing the .gz, before removing the original -- both files
    exist. partitions() prefers the original, so nothing is lost, and the next
    run verifies the pair and finishes the job.
  * a partition still being appended to -- excluded by date (UTC, matching how
    the log partitions) and again by mtime, so an active file is never touched.
  * an open handle on Windows, which makes a file undeletable. EventLog now
    closes handles for previous days, and a PermissionError here is reported
    and skipped rather than left half-done.
"""

from __future__ import annotations

import argparse
import datetime
import gzip
import hashlib
import shutil
import sys
import time
from pathlib import Path

from shared.eventlog import EVENTS_DIR, open_partition

# A partition whose file changed this recently is treated as live, whatever its
# date says. Belt and braces for a collector running behind, or a clock skew
# across the UTC boundary.
MIN_IDLE_SECONDS = 3600.0

# 6 rather than 9: on this data 9 buys about 3% for roughly triple the CPU.
# The measured 12.9x above is at this level.
GZIP_LEVEL = 6


def _today_utc() -> datetime.date:
    return datetime.datetime.now(datetime.timezone.utc).date()


def _digest(fh) -> tuple[str, int]:
    """(sha256, line count) of a text stream, read in chunks."""
    h = hashlib.sha256()
    lines = 0
    while True:
        chunk = fh.read(1 << 20)
        if not chunk:
            break
        h.update(chunk.encode("utf-8") if isinstance(chunk, str) else chunk)
        lines += chunk.count("\n" if isinstance(chunk, str) else b"\n")
    return h.hexdigest(), lines


def candidates(root: Path | None = None, keep_days: int = 1,
               now: float | None = None) -> list[Path]:
    """Finished .jsonl partitions eligible for compression, oldest first.

    `keep_days` is how many recent UTC days stay uncompressed; 1 means only
    today's. Dates are UTC because that is how eventlog partitions -- using
    local dates here would compress a partition the collector still considers
    current.
    """
    base = root or EVENTS_DIR
    if not base.exists():
        return []
    now = now if now is not None else time.time()
    cutoff = _today_utc() - datetime.timedelta(days=max(0, keep_days) - 1)
    out = []
    for p in sorted(base.glob("date=*/venue=*/events.jsonl")):
        day = p.parent.parent.name.removeprefix("date=")
        try:
            if datetime.date.fromisoformat(day) >= cutoff:
                continue
        except ValueError:
            continue  # not a date partition; leave it alone
        if now - p.stat().st_mtime < MIN_IDLE_SECONDS:
            continue
        out.append(p)
    return out


def compress(path: Path, dry_run: bool = False) -> dict:
    """Gzip one partition, verifying before the original is removed.

    Returns a result dict; `ok` is False only when the original is still on
    disk and intact, so a failure here never costs data.
    """
    before = path.stat().st_size
    gz = path.with_suffix(".jsonl.gz")
    res = {"path": path, "before": before, "after": 0, "ok": False, "note": ""}

    if dry_run:
        res.update(ok=True, note="dry-run")
        return res

    with path.open("r", encoding="utf-8") as f:
        want_hash, want_lines = _digest(f)

    # Already-compressed pair: the crash state. Verify and finish the job
    # rather than redoing the work.
    if gz.exists():
        with open_partition(gz) as f:
            got_hash, _ = _digest(f)
        if got_hash != want_hash:
            res["note"] = "existing .gz does not match; left both in place"
            return res
        res.update(after=gz.stat().st_size, ok=True, note="resumed")
        return _drop(path, res)

    tmp = path.with_suffix(".jsonl.gz.tmp")
    try:
        with path.open("rb") as src, gzip.open(tmp, "wb",
                                               compresslevel=GZIP_LEVEL) as dst:
            shutil.copyfileobj(src, dst, 1 << 20)

        with gzip.open(tmp, "rt", encoding="utf-8") as f:
            got_hash, got_lines = _digest(f)
        if got_hash != want_hash or got_lines != want_lines:
            tmp.unlink(missing_ok=True)
            res["note"] = (f"verify FAILED ({got_lines} lines vs {want_lines}); "
                           f"original untouched")
            return res

        tmp.replace(gz)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        res["note"] = f"{type(e).__name__}: {e}"
        return res

    res.update(after=gz.stat().st_size, ok=True)
    return _drop(path, res)


def _drop(path: Path, res: dict) -> dict:
    """Remove the original now that a verified copy exists."""
    try:
        path.unlink()
    except PermissionError as e:
        # Windows: something still holds the file open. The .gz is verified, so
        # nothing is lost -- partitions() prefers the original and the next run
        # takes the `resumed` path above.
        res["note"] = f"gz written and verified, original still locked ({e})"
        res["after"] = res["before"] + res["after"]
    return res


# ---------- data/raw: whole JSON documents, not JSONL ----------

RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"


def compact_raw(raw_dir: Path | None = None, keep_days: int = 1,
                dry_run: bool = False, verbose: bool = True) -> dict:
    """Gzip the aged board snapshots in data/raw.

    THESE WERE NEVER BEING COMPRESSED. run/backfill.py globs `pp_board_*.json*`
    and reads `.gz` transparently -- its own comment says "snapshots get
    gzipped as they age" -- but nothing ever gzipped them, and run/doctor.py
    reported "13 board payloads (0 compressed)" without anyone reading it as a
    problem. Measured on a real snapshot: 25.8 MB -> 1.0 MB, 25.2x.

    A DIFFERENT VERIFY FROM THE PARTITIONS ABOVE. Those are JSONL, so they are
    checked by hashing lines. A snapshot is one JSON document, so it is checked
    by hashing BYTES -- the original must come back out of the .gz exactly.
    Line-hashing a single-line file would compare almost nothing.

    Never deletes an original until its .gz is written AND verified.
    """
    raw_dir = raw_dir or RAW_DIR
    if not raw_dir.exists():
        return {"files": 0, "failed": 0, "before": 0, "after": 0, "saved": 0}

    cutoff = time.time() - keep_days * 86400
    done = failed = before = after = 0

    for path in sorted(raw_dir.glob("pp_board_*.json")):
        if path.stat().st_mtime > cutoff:
            continue

        gz = path.with_suffix(".json.gz")
        size = path.stat().st_size

        if dry_run:
            if verbose:
                print(f"  would compress {path.name} ({size / 1e6:.1f} MB)")
            done += 1
            before += size
            continue

        want = hashlib.sha256(path.read_bytes()).hexdigest()
        tmp = path.with_suffix(".json.gz.tmp")
        try:
            with path.open("rb") as src, gzip.open(tmp, "wb",
                                                   compresslevel=GZIP_LEVEL) as dst:
                shutil.copyfileobj(src, dst, 1 << 20)

            with gzip.open(tmp, "rb") as f:
                got = hashlib.sha256(f.read()).hexdigest()

            if got != want:
                tmp.unlink(missing_ok=True)
                failed += 1
                if verbose:
                    print(f"  VERIFY FAILED {path.name}; original untouched")
                continue

            tmp.replace(gz)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            failed += 1
            if verbose:
                print(f"  {path.name}: {type(e).__name__}: {e}")
            continue

        gz_size = gz.stat().st_size
        res = _drop(path, {"before": size, "after": gz_size})
        done += 1
        before += size
        after += res["after"]
        if verbose:
            print(f"  {path.name} -> .gz  "
                  f"{size / 1e6:.1f} -> {gz_size / 1e6:.1f} MB "
                  f"({size / gz_size:.1f}x)")

    if verbose and done:
        print(f"  raw: {before / 1e6:,.1f} MB -> {after / 1e6:,.1f} MB"
              + (f"   ({before / after:.1f}x)" if after else ""))

    return {"files": done, "failed": failed, "before": before,
            "after": after, "saved": before - after}


def run(root: Path | None = None, keep_days: int = 1,
        dry_run: bool = False, verbose: bool = True) -> dict:
    from shared import runlog

    with runlog.track("compact_events") as _run:
        res = _run_inner(root, keep_days, dry_run, verbose)

        # data/raw rides the SAME scheduled job rather than a twelfth task.
        # It is the same operation (gzip something aged, verify, drop the
        # original) on the same cadence, and a separate task is a separate
        # thing to notice has stopped running.
        #
        # `root` IS HONOURED HERE TOO. Defaulting to the real data/raw meant a
        # caller that passed a tmp root -- every test, and anyone trying this
        # against a copy -- still reached into production and compressed live
        # snapshots. `root` means "this whole tree", not "the events half".
        raw_dir = (root / "raw") if root else None
        raw = compact_raw(raw_dir=raw_dir, keep_days=keep_days,
                          dry_run=dry_run, verbose=verbose)
        res["raw_files"] = raw["files"]
        res["failed"] += raw["failed"]
        res["before"] += raw["before"]
        res["after"] += raw["after"]
        res["saved"] += raw["saved"]

        _run.update(dry_run=dry_run, **res,
                    ratio=round(res["before"] / res["after"], 2)
                    if res["after"] else None)
    return res


def _run_inner(root: Path | None, keep_days: int,
               dry_run: bool, verbose: bool) -> dict:
    todo = candidates(root, keep_days)
    total_before = total_after = 0
    done = failed = 0
    for p in todo:
        r = compress(p, dry_run=dry_run)
        day = p.parent.parent.name.removeprefix("date=")
        venue = p.parent.name.removeprefix("venue=")
        if r["ok"]:
            done += 1
            total_before += r["before"]
            total_after += r["after"]
            if verbose and dry_run:
                print(f"  {day} {venue:<18} {r['before'] / 1e6:8.2f} MB  "
                      f"would compress")
            elif verbose:
                ratio = (r["before"] / r["after"]) if r["after"] else 0.0
                print(f"  {day} {venue:<18} {r['before'] / 1e6:8.2f} MB -> "
                      f"{r['after'] / 1e6:7.2f} MB  {ratio:5.1f}x"
                      + (f"  [{r['note']}]" if r["note"] else ""))
        else:
            failed += 1
            print(f"  {day} {venue:<18} SKIPPED: {r['note']}", file=sys.stderr)

    saved = total_before - total_after
    if verbose:
        if not todo:
            print("nothing to compact "
                  f"(keeping the last {keep_days} UTC day(s) uncompressed)")
        else:
            print(f"\n{done} partition(s){' [dry-run]' if dry_run else ''}, "
                  f"{failed} skipped")
            if dry_run:
                print(f"  {total_before / 1e6:,.1f} MB would be compressed "
                      f"(~{total_before / 1e6 / 12.9:,.1f} MB after, at the "
                      f"12.9x measured on real data)")
            elif total_after:
                print(f"  {total_before / 1e6:,.1f} MB -> {total_after / 1e6:,.1f} MB"
                      f"   saved {saved / 1e6:,.1f} MB"
                      f"   ({total_before / total_after:.1f}x)")
    return {"partitions": done, "failed": failed,
            "before": total_before, "after": total_after, "saved": saved}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--keep-days", type=int, default=1,
                    help="recent UTC days to leave uncompressed (default 1: "
                         "only today)")
    ap.add_argument("--dry-run", action="store_true",
                    help="list what would be compressed, change nothing")
    ap.add_argument("--root", type=Path, default=None)
    a = ap.parse_args()
    r = run(root=a.root, keep_days=a.keep_days, dry_run=a.dry_run)
    return 1 if r["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
