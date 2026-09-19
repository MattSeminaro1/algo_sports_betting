"""Append-only event log: every message we ever received, replayable.

This is the bet_log.jsonl idea applied to market data. Ticks stream past once;
anything not written down is gone, and every question worth asking ("do gaps
persist long enough to trade?") is a question about history.

WHY JSONL AND NOT PARQUET
-------------------------
Parquet is the better analysis format and we compact to it below -- but it
CANNOT be safely appended to. A Parquet file's metadata footer is written when
the file closes, so a collector killed mid-session leaves a corrupt file and
loses the whole session. JSONL appends a line at a time: kill it whenever you
like and you lose at most a partial final line, which the reader skips.

So the ingest format is chosen for crash-safety and the analysis format for
speed, and `compact()` moves data from one to the other once a day is done.

REPLAY ORDERS BY ingest_ts, NOT source_ts
-----------------------------------------
This is the point of the whole module. Replay must reproduce what the system
KNEW and WHEN. Ordering by source_ts would hand the engine a message stamped
earlier by the venue but received later by us -- information from the future.
Each file is append-only in ingest order, and replay is a k-way merge across
them. See envelope.py for the longer argument.

HOW SORTED "ALREADY SORTED" ACTUALLY IS -- MEASURED, AND NOT FULLY EXPLAINED
----------------------------------------------------------------------------
This file used to claim each partition "is already sorted", full stop. Nothing
in production calls replay(), so that claim had never been checked against
real data, and heapq.merge on inputs that are not sorted returns output that
is not sorted -- silently.

Measured over 79,188 real envelopes with ordering_report():

    991 inversions against the running high-water mark, worst 1.001s,
    all of them in one partition (date=2026-09-06/venue=parlayapi).

Not microseconds. At the largest, the stamp steps back a full second --
21:43:22.023 -> 21:43:21.022 -- and the venue_id's bookmaker changes at the
same point, betmgm -> caesars. The pattern repeats at book boundaries inside a
single writer burst.

THE CAUSE IS NOT ESTABLISHED. Two candidates, neither confirmed: the wall
clock (ingest_ts is envelope.now_ts() = time.time(), chosen deliberately
because these values are compared ACROSS PROCESSES, which a monotonic clock
cannot do -- but NTP steps microseconds, not a second), or the order in which
a frame's rows are stamped versus appended. Writing a mechanism here that has
not been demonstrated is how a number nobody checked becomes a fact everyone
cites, so this says what was measured and stops.

WHAT IT MEANS FOR REPLAY: a one-second inversion is well inside the latency
this data is used at -- price_age_s on these quotes runs to tens of seconds --
so replay is usable now. It is NOT the exact "what we knew and when" the
opening argument promises, and any consumer that cares about sub-second
ordering must sort rather than trust the merge. ordering_report() exists so
the number is checked rather than assumed, and so a genuine fault -- a real
clock jump, or two writers with skewed clocks on one partition -- is
distinguishable from what is already there.

Layout:
    data/events/date=2026-08-26/venue=kalshi/events.jsonl
"""

from __future__ import annotations

import datetime
import gzip
import heapq
import json
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

from shared.envelope import Envelope

ROOT = Path(__file__).resolve().parent.parent
EVENTS_DIR = ROOT / "data" / "events"


def _day(ts: float) -> str:
    """UTC date for partitioning. UTC, not local: a collector running past
    local midnight must not split a continuous stream on a boundary that only
    exists in one timezone."""
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d")


def _partition(day: str, venue: str) -> Path:
    return EVENTS_DIR / f"date={day}" / f"venue={venue}" / "events.jsonl"


class EventLog:
    """Append-only writer. One open handle per (day, venue) partition.

    Not thread-safe by design -- it is driven by a single asyncio consumer, and
    adding a lock would imply a concurrency model we don't have.
    """

    def __init__(self, root: Path | None = None, flush_every_write: bool = True):
        self.root = root or EVENTS_DIR
        # Durability over throughput: at dozens of messages/sec the fsync cost
        # is irrelevant, and an unflushed buffer is exactly what you lose in the
        # crash you were logging to diagnose.
        self.flush_every_write = flush_every_write
        self._handles: dict[tuple[str, str], object] = {}
        self.written = 0

    def _handle(self, day: str, venue: str):
        key = (day, venue)
        h = self._handles.get(key)
        if h is None:
            # Yesterday's partitions are finished the moment a new UTC day
            # starts, but their handles used to stay open for the life of the
            # process. On Windows an open handle makes the file undeletable, so
            # run/compact_events.py could compress a partition and then fail to
            # remove the original -- leaving both copies and saving nothing.
            for k in [k for k in self._handles if k[0] != day]:
                try:
                    self._handles.pop(k).close()
                except Exception:  # noqa: BLE001 -- closing must never raise
                    pass
            path = self.root / f"date={day}" / f"venue={venue}" / "events.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            h = path.open("a", encoding="utf-8")
            self._handles[key] = h
        return h

    def append(self, env: Envelope) -> None:
        h = self._handle(_day(env.ingest_ts), env.venue)
        h.write(env.to_json() + "\n")
        if self.flush_every_write:
            h.flush()
        self.written += 1

    def close(self) -> None:
        for h in self._handles.values():
            try:
                h.close()
            except Exception:
                pass
        self._handles.clear()

    def __enter__(self) -> "EventLog":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def open_partition(path: Path):
    """Text handle for a partition, compressed or not.

    A closed day is gzipped by run/compact_events.py -- 12.9x on real data --
    and every reader here goes through this, so the archive stays replayable
    with no caller aware of which form it is in.
    """
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8")
    return path.open("r", encoding="utf-8")


def _read_file(path: Path) -> Iterator[Envelope]:
    """Yield envelopes from one partition, skipping unreadable lines.

    A truncated final line is the NORMAL result of killing a collector, so it
    is skipped rather than raised -- refusing to read a day of data because its
    last line is half-written would be the wrong trade.
    """
    with open_partition(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield Envelope.from_json(line)
            except (json.JSONDecodeError, KeyError):
                continue


def partitions(root: Path | None = None, days: Iterable[str] | None = None,
               venues: Iterable[str] | None = None) -> list[Path]:
    base = root or EVENTS_DIR
    if not base.exists():
        return []
    want_days = set(days) if days else None
    want_venues = set(venues) if venues else None
    out = []
    for d in sorted(base.glob("date=*/venue=*")):
        day = d.parent.name.removeprefix("date=")
        venue = d.name.removeprefix("venue=")
        if want_days and day not in want_days:
            continue
        if want_venues and venue not in want_venues:
            continue
        # Plain wins when both exist. That pairing is the crash state of
        # compaction -- gzip written, original not yet removed -- and the
        # original is the copy that was never re-encoded.
        plain, gz = d / "events.jsonl", d / "events.jsonl.gz"
        if plain.exists():
            out.append(plain)
        elif gz.exists():
            out.append(gz)
    return out


def replay(root: Path | None = None, days: Iterable[str] | None = None,
           venues: Iterable[str] | None = None,
           start_ts: float | None = None, end_ts: float | None = None) -> Iterator[Envelope]:
    """Replay history in ingest_ts order -- the order we actually learned things.

    Feed this to the same signal engine the live bus feeds, and backtest and
    live cannot diverge, because they are the same code path.
    """
    streams = [_read_file(p) for p in partitions(root, days, venues)]
    if not streams:
        return
    for env in heapq.merge(*streams, key=lambda e: e.ingest_ts):
        if start_ts is not None and env.ingest_ts < start_ts:
            continue
        if end_ts is not None and env.ingest_ts > end_ts:
            break
        yield env


# How each venue is DRIVEN. Silence means a different thing for each, so a
# single threshold cannot judge them -- which is the mistake this table exists
# to stop me repeating. (The nws / kalshi_weather POLL venues, driven by the
# never-installed "Kalshi Weather Logger" task via run_weather.cmd, were
# removed with that logger on 2026-09-16.)
#
#   parlayapi              prediction/parlay_ws.py (deleted 2026-09-16), a real WebSocket, USED TO be
#                          driven by the "algo - stream" task at logon
#                          (run/stream.py). SUPERVISED 2026-09-07 through
#                          2026-09-15: run/stream.py retired on the latter
#                          date, so this venue is UNSUPERVISED AGAIN, same as
#                          before 2026-09-07: nothing starts it, and its old
#                          partitions were deleted 2026-09-14 as retired
#                          history with nothing left writing them.
#
#   board_live             BoardLive.ParlaySocket -> BoardLive.Matcher ->
#                          BoardLive.Archive (phx/board_live), a real
#                          WebSocket, writing every MATCHED row as it is made.
#                          This is what actually replaced run/stream.py's
#                          durable half, and it has been writing since
#                          2026-09-11 -- the comment that used to sit in the
#                          parlayapi entry above, saying no durable event log
#                          existed any more, was wrong for four days while this
#                          venue was quietly the largest partition on the disk
#                          (284MB on 2026-09-15 alone).
#
#                          Same every_s as parlayapi and for the same reason:
#                          same upstream socket, same overnight thinness.
#                          SUPERVISED since 2026-09-15, when it was finally
#                          given something to start it: the Windows service
#                          board_live_board_live, installed by
#                          deploy/board_live_service.ps1. Before that nothing
#                          started it at all -- docs/live_ui.md said to run
#                          `mix phx.server` by hand -- which is why
#                          date=2026-09-15 holds nothing between 14:29 and
#                          00:33 UTC: the box rebooted and no human was there
#                          to retype the command.
#
# `supervised` is the load-bearing field. An unsupervised venue that is silent
# is not broken, it is UNCONFIGURED, and reporting it as a fault every hour is
# how a check earns being ignored. parlayapi went back to being exactly that
# on 2026-09-15 -- flipping `supervised` back to False is what stops
# check_streams from raising a permanent false alarm for something no longer
# configured to run at all, the same class of bug run/doctor.py's now-removed
# check_collector/check_streams_by_sport were quietly committing in the
# meantime.
#
# every_s for a stream is not a cadence -- frames arrive continuously or not at
# all. It is the SILENCE a live collector should never reach, and 1h (late at
# 2h, via LATE_FACTOR) is deliberately loose: individual sports go quiet
# overnight and four of the eleven capture nothing at all today (1013 "snapshot
# unavailable" on MLB, NFL, NCAAF, tennis). Two hours with NOT ONE venue
# writing means the collector is down, not that the slate is thin. Kept on
# the (now unsupervised) parlayapi entry in case it is ever driven again.
VENUE_CADENCE: dict[str, dict] = {
    "parlayapi":      {"driver": "stream", "every_s": 3600.0, "supervised": False},
    "board_live":     {"driver": "stream", "every_s": 3600.0, "supervised": True},
}

# An unknown venue is assumed supervised: a feed nobody declared is more likely
# forgotten than deliberate, and the failure mode we want is a question, not
# silence.
DEFAULT_CADENCE = {"driver": "unknown", "every_s": 3600.0, "supervised": True}

# A pass is late once it has missed two intervals. One missed pass is a
# transient the scheduler retries on its own.
LATE_FACTOR = 2.0

# The basenames a partition's events can live under, for FRESHNESS ONLY.
#
# Python writes events.jsonl (see path_for / EventLog). The Elixir data lake
# writes matched.jsonl into the same date=/venue= tree -- deliberately, so it
# "lands somewhere Python's existing tooling already knows how to find", as
# BoardLive.Archive's moduledoc puts it. It did not: every reader here looked
# for exactly "events.jsonl", so from Python the board_live venue appeared to
# be an empty directory. venue_freshness reported it INFINITELY old, the doctor
# rendered that as "unreadable", and three separate comments in this repo
# concluded from the tooling's own silence that no durable log existed at all.
# It did; it was the biggest thing on the disk.
#
# FRESHNESS ONLY, and the boundary is deliberate. partitions()/replay() and
# run/compact_events.py still read events.jsonl alone, because:
#   - matched.jsonl carries a DIFFERENT schema (an ISO-8601 `at`, no
#     `ingest_ts`), and replay() orders by ingest_ts. Feeding it these rows
#     would silently reorder history.
#   - phx/board_live has its OWN compactor for matched.jsonl. Pointing
#     compact_events at them too puts two compactors on one file.
# Reading "has anything arrived lately" needs neither of those things: with no
# ingest_ts to parse, _last_ingest_ts returns None and the reading falls back
# to mtime, which for a file being appended to right now is the honest answer.
# THE TWO ARCHIVE BASENAMES. `events.jsonl` is run/ingest's; `matched.jsonl`
# is phx/board_live's. Nothing but the name distinguishes them to a reader
# globbing the tree, and assuming only the first cost four days once already
# (freshness checks reported a dead archive beside a busy one) and then again
# in run/query.py's --events, which could not see board_live at all.
#
# Public and shared for that reason: a third copy of this list is a third
# chance to enumerate it wrong.
ARCHIVE_STEMS = ("events", "matched")
_FRESHNESS_STEMS = ARCHIVE_STEMS  # historical name, still referenced below

_TAIL_BYTES = 65536


def _tail_lines(path: Path, want: int) -> list[str]:
    """The last complete lines of a file, reading at most `want` bytes.

    Doubles the window if the read holds no complete line, so one oversized
    event cannot make the tail come back empty -- that reverts freshness to
    the mtime this function exists to stop trusting, and it does so silently.
    """
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        while True:
            fh.seek(max(0, size - want))
            # A seek lands mid-character on multibyte UTF-8; errors="ignore"
            # drops the fragment, and the partial FIRST line is discarded
            # below anyway.
            chunk = fh.read().decode("utf-8", "ignore")
            lines = chunk.splitlines()
            # Unless we read from byte zero, the first line is a fragment.
            if want < size:
                lines = lines[1:]
            if lines or want >= size:
                return lines
            want *= 2


def _last_ingest_ts(path: Path) -> float | None:
    """ingest_ts of the last parseable event, or None.

    Reads the TAIL of a plain file rather than the whole thing -- the live
    partition reaches several MB and this is sampled on a timer.

    Returns None rather than raising on anything malformed. This is called
    once per venue inside a loop, and an exception here does not cost one
    venue's reading, it costs the whole sweep: every stream_age_h series and
    both counters stop being written, while Grafana's unbounded
    "ORDER BY ts DESC LIMIT 1" keeps showing the last good value. A panel
    that stays green because measurement stopped is the worst failure
    available.
    """
    try:
        if path.suffix == ".gz":
            # Compacted files are small (a few hundred KB) and gzip has no
            # seekable tail, so scan.
            last = None
            with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if '"ingest_ts"' in line:
                        last = line
            lines = [last] if last else []
        else:
            lines = _tail_lines(path, _TAIL_BYTES)
    except (OSError, EOFError):     # BadGzipFile is an OSError subclass
        return None
    for line in reversed(lines):
        try:
            ts = json.loads(line)["ingest_ts"]
            # Inside the try: a string or null ingest_ts makes this comparison
            # raise TypeError, and it used to raise it from OUTSIDE the guard.
            return ts / 1000.0 if ts > 1e11 else float(ts)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            continue
    return None


def venue_freshness(root: Path | None = None) -> list[dict]:
    """Seconds since each VENUE last wrote an event, freshest first.

    This is what a feed's health actually is. It fails by going silent, and it
    writes no row to `runs` -- a long-lived collector never finishes, so there
    is nothing to log and a jobs table cannot show it.

    NOT THE FILE MTIME
    ------------------
    It was, and mtime is a lie: COMPACTION REWRITES THE FILE. parlayapi's last
    event is 2026-09-02 22:37 and its file was stamped 2026-09-03 20:10, so the
    gzip pass made a dead venue look 21 hours fresher than it is -- and it does
    that on a schedule, so the longer a venue is dead the more reliably
    something touches it. mtime survives only as the fallback for a partition
    holding no parseable event.
    """
    base = root or EVENTS_DIR
    if not base.exists():
        return []
    now = time.time()
    newest: dict[str, tuple[str, Path]] = {}
    sizes: dict[str, int] = {}
    seen_venues: set[str] = set()
    for d in base.glob("date=*/venue=*"):
        day = d.parent.name.removeprefix("date=")
        venue = d.name.removeprefix("venue=")
        # RECORDED BEFORE THE is_dir GUARD -- the fourth way a venue could
        # leave this list, and the one still open after the last three were
        # closed. A stray regular file named `venue=X`, or a directory whose
        # is_dir() returns False because Path.is_dir() swallows OSError on a
        # permission or handle race, dropped venue X entirely: no age series,
        # not counted late, and the doctor saying "no event-log partitions
        # yet" instead of naming a fault.
        seen_venues.add(venue)
        if not d.is_dir():
            continue
        # PLAIN WINS over the gzip, matching partitions(). That pairing is
        # compaction's crash state -- gzip written, original not yet removed,
        # which compact_events tolerates because Windows may hold the original
        # open -- and the gzip carries the NEWER mtime while the plain file
        # carries the newer EVENTS. Picking by mtime read a venue that wrote
        # ten seconds ago as 24 hours silent, and tripped `late`.
        # NAMED files, never a bare glob over the directory:
        # `events.jsonl.gz.tmp` (compaction in flight, or its residue) and
        # `events.parquet` both sort newest by mtime, parse as nothing, and
        # pushed the age back onto the mtime -- one of them reporting a
        # NEGATIVE age. Size sums the partition; freshness reads `chosen`.
        # exists() then stat() is two syscalls with a gap between them, and
        # compact_events._drop unlinks events.jsonl the moment its verified
        # .gz is in place. An unlink landing in that gap raised
        # FileNotFoundError out of this whole function, which metrics
        # swallowed into "no venues at all" and the doctor turned into a FAIL.
        # A size is a nice-to-have; it must not be able to end the sweep.
        #
        # Plain wins over gz WITHIN a stem (that pairing is compaction's crash
        # state, and the plain file carries the newer events); the first stem
        # that has anything wins overall. A partition never holds both in
        # practice -- one writer owns a venue.
        #
        # ONE GUARDED stat() PER FILE, and no exists(). Path.exists() only
        # swallows an OSError whose errno is in pathlib's ignore list, and
        # re-raises anything else -- including a FileNotFoundError carrying no
        # errno at all. So the "existence" probe this function used to open
        # with could itself throw the exception the rest of the body is so
        # careful to contain, killing every OTHER venue's reading with it. The
        # size we already have to take is the same syscall, so asking once and
        # catching is both safer and cheaper than asking twice.
        chosen = None
        for stem in _FRESHNESS_STEMS:
            present = []
            for f in (d / f"{stem}.jsonl", d / f"{stem}.jsonl.gz"):
                try:
                    size = f.stat().st_size
                except OSError:
                    continue
                sizes[venue] = sizes.get(venue, 0) + size
                present.append(f)
            if chosen is None and present:
                chosen = present[0]
        # A venue whose only partition holds neither named file used to be
        # dropped from the result ENTIRELY -- no stream_age_h series and no
        # lateness, which defeats "0 late means nothing is late" by making the
        # venue disappear instead. Absence must be reportable.
        if chosen is None:
            continue
        # By PARTITION DATE, not mtime. The directory name is the day the
        # events belong to; mtime is whenever something last touched the file,
        # which is the number this function exists to stop trusting.
        if day > newest.get(venue, ("", chosen))[0]:
            newest[venue] = (day, chosen)

    out = []
    unreadable = set()
    for venue, (_day, path) in newest.items():
        seen = _last_ingest_ts(path)
        # mtime only when no event in the file parses -- a partial final line,
        # or a partition holding something else entirely.
        try:
            fallback = path.stat().st_mtime
        except OSError:
            # NOT `continue`. The last fix made an EMPTY partition reportable
            # and left this second path by which a venue silently leaves the
            # list -- the same class of bug, one branch over. It is reachable:
            # `chosen` is bound during the directory scan and stat()ed here in
            # a second pass, so a compaction unlinking events.jsonl in between
            # made the venue disappear from a concurrent sweep.
            unreadable.add(venue)
            continue
        age = now - (seen if seen is not None else fallback)
        cad = VENUE_CADENCE.get(venue, DEFAULT_CADENCE)
        every = cad["every_s"]
        out.append({
            "venue": venue,
            "age_s": age,
            "age_h": age / 3600.0,
            "bytes": sizes.get(venue, 0),
            "from_mtime": seen is None,
            "driver": cad["driver"],
            "supervised": cad["supervised"],
            "expected_every_s": every,
            # Only a supervised venue can be late: something is meant to be
            # driving it. An unsupervised one is idle by construction.
            "late": bool(cad["supervised"] and every and age > every * LATE_FACTOR),
            "readable": True,
        })

    # Venues whose partitions exist but hold nothing readable. Reported as
    # INFINITELY old rather than omitted: dropping them let a venue answer
    # "late?" by not being in the list at all.
    #
    # BOTH ways that happens: no named file in the partition at all, and a
    # file that disappeared between the scan and the stat. Enumerating every
    # path out of the list is the point -- covering one of them is what left
    # the invariant broken last time.
    for venue in sorted((seen_venues - set(newest)) | unreadable):
        cad = VENUE_CADENCE.get(venue, DEFAULT_CADENCE)
        out.append({
            "venue": venue,
            "age_s": float("inf"),
            "age_h": float("inf"),
            "bytes": sizes.get(venue, 0),
            "from_mtime": False,
            "driver": cad["driver"],
            "supervised": cad["supervised"],
            "expected_every_s": cad["every_s"],
            "late": bool(cad["supervised"] and cad["every_s"]),
            "readable": False,
        })
    return sorted(out, key=lambda d: d["age_s"])


def ordering_report(root: Path | None = None,
                    venues: Iterable[str] | None = None) -> dict:
    """How far from sorted the log actually is, per partition and merged.

    Nothing in production calls replay(), so the property the whole design
    rests on had never been checked against real data. It holds, but not
    exactly: see the module docstring. This measures it rather than asserting
    it, so a REAL ordering fault -- a clock step, or two writers with skewed
    clocks sharing a partition -- is visible instead of hiding among the
    microsecond noise.

    `worst_s` is the number that matters. Sub-millisecond is the wall clock;
    seconds is a fault.
    """
    files = []
    for p in partitions(root, venues=venues):
        prev, inv, worst, n = None, 0, 0.0, 0
        for env in _read_file(p):
            n += 1
            if prev is not None and env.ingest_ts < prev:
                inv += 1
                worst = max(worst, prev - env.ingest_ts)
            prev = env.ingest_ts if prev is None else max(prev, env.ingest_ts)
        if n:
            files.append({"partition": str(p.parent.relative_to(p.parents[2])),
                          "events": n, "inversions": inv,
                          "worst_s": round(worst, 6)})

    prev, inv, worst, n = None, 0, 0.0, 0
    for env in replay(root, venues=venues):
        n += 1
        if prev is not None and env.ingest_ts < prev:
            inv += 1
            worst = max(worst, prev - env.ingest_ts)
        prev = env.ingest_ts if prev is None else max(prev, env.ingest_ts)

    return {
        "events": n,
        "inversions": inv,
        "worst_s": round(worst, 6),
        "files": files,
        "unsorted_files": sum(1 for f in files if f["inversions"]),
    }


def stats(root: Path | None = None) -> dict:
    """Quick inventory: what have we actually collected?"""
    counts: dict[str, int] = {}
    spans: dict[str, list[float]] = {}
    for p in partitions(root):
        venue = p.parent.name.removeprefix("venue=")
        for env in _read_file(p):
            counts[venue] = counts.get(venue, 0) + 1
            s = spans.setdefault(venue, [env.ingest_ts, env.ingest_ts])
            s[0], s[1] = min(s[0], env.ingest_ts), max(s[1], env.ingest_ts)
    return {v: {"events": counts[v],
                "hours": round((spans[v][1] - spans[v][0]) / 3600, 2)}
            for v in counts}


def compact(day: str, root: Path | None = None) -> list[Path]:
    """Rewrite a finished day's JSONL partitions as Parquet for analysis.

    Only run on a day that is DONE -- compacting a partition still being
    appended to would drop whatever arrives after the read. Requires pyarrow;
    if it isn't installed this is a no-op and JSONL stays queryable by DuckDB
    anyway, just slower.
    """
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        return []
    out = []
    for p in partitions(root, days=[day]):
        rows = [{"venue": e.venue, "kind": e.kind, "venue_id": e.venue_id,
                 "source_ts": e.source_ts, "ingest_ts": e.ingest_ts,
                 "seq": e.seq, "market_key": e.market_key,
                 "payload": json.dumps(e.payload, separators=(",", ":"))}
                for e in _read_file(p)]
        if not rows:
            continue
        target = p.with_name("events.parquet")
        pq.write_table(pa.Table.from_pylist(rows), target, compression="zstd")
        out.append(target)
    return out


if __name__ == "__main__":
    import shutil
    import tempfile

    from shared.envelope import QUOTE, make

    tmp = Path(tempfile.mkdtemp()) / "events"
    base = 1_700_000_000.0

    # Interleave two venues, and give one of them a source_ts that is EARLIER
    # than the other's while being ingested LATER -- the lookahead trap.
    with EventLog(root=tmp) as log:
        a = make("kalshi", QUOTE, "K1", {"p": 0.55}, source_ts=base + 0.0)
        object.__setattr__(a, "ingest_ts", base + 5.0)
        b = make("dkex", QUOTE, "D1", {"p": 0.60}, source_ts=base + 3.0)
        object.__setattr__(b, "ingest_ts", base + 4.0)
        log.append(b)   # we genuinely learned dkex first
        log.append(a)
        assert log.written == 2

    got = list(replay(root=tmp))
    assert len(got) == 2, got
    assert [e.venue for e in got] == ["dkex", "kalshi"], \
        "replay must order by ingest_ts (what we knew), not source_ts"

    # Filtering
    assert len(list(replay(root=tmp, venues=["kalshi"]))) == 1
    assert len(list(replay(root=tmp, start_ts=base + 4.5))) == 1

    # A half-written final line -- what killing a collector actually produces.
    p = partitions(root=tmp)[0]
    with p.open("a", encoding="utf-8") as f:
        f.write('{"venue":"dkex","kind":"quo')
    assert len(list(replay(root=tmp))) == 2, "torn final line must be skipped, not fatal"

    s = stats(root=tmp)
    assert s["kalshi"]["events"] == 1 and s["dkex"]["events"] == 1, s

    shutil.rmtree(tmp.parent, ignore_errors=True)
    print("eventlog self-tests passed")
    print(f"  replay order (by ingest_ts): {[e.venue for e in got]}")
