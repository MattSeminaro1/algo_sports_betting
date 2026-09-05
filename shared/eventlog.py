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
Each file is append-only in ingest order, so each is already sorted, and replay
is a k-way merge across them. See envelope.py for the longer argument.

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


def venue_freshness(root: Path | None = None) -> list[dict]:
    """Seconds since each stream VENUE last wrote, newest first.

    This is what a stream's health actually is. A stream fails by going
    silent, and it writes no row to `runs` -- it never finishes, so there is
    nothing to log and a jobs table cannot show it.

    The dashboard measured `quotes` instead and called that "the stream's
    heartbeat". Wrong on both counts: `quotes` is written by an ON-DEMAND odds
    fetch from the UI, not by any stream, and the real streams live here. At
    the time that panel would have read "silent for 17 hours", kalshi_weather
    and nws had both written 36 seconds earlier.

    Per venue, not pooled, because they fail independently -- parlayapi has
    been quiet for two days while the other two are live, and a single
    "stream age" would report whichever was freshest and hide it.
    """
    base = root or EVENTS_DIR
    if not base.exists():
        return []
    now = time.time()
    newest: dict[str, float] = {}
    sizes: dict[str, int] = {}
    for p in base.glob("date=*/venue=*/*"):
        if not p.is_file():
            continue
        venue = p.parent.name.split("=", 1)[-1]
        st = p.stat()
        if st.st_mtime > newest.get(venue, 0.0):
            newest[venue] = st.st_mtime
        sizes[venue] = sizes.get(venue, 0) + st.st_size
    return sorted(
        ({"venue": v, "age_s": now - m, "age_h": (now - m) / 3600.0,
          "bytes": sizes.get(v, 0)} for v, m in newest.items()),
        key=lambda d: d["age_s"])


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
