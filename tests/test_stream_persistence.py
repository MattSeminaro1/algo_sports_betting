"""A stream that keeps nothing is a stream you cannot check, replay or trust.

prediction/parlay_ws.py publishes Envelopes onto the bus and owns no state,
which is the right separation -- and it left the stream with no way to write
anything down. Its module docstring has always shown `--log`; the parser never
defined it, so the documented command exits 2.

The cost was measurable: a 45-second session produced 2,567 rows and zero bytes
on disk, and venue=parlayapi still read 71 hours silent immediately afterwards.
"Ticks stream past once; anything not written down is gone" is the opening
argument of eventlog.py, and the one real stream was the one not writing.
"""

import asyncio
import pathlib
import re

import pytest

from prediction import parlay_ws
from shared.bus import Bus
from shared.envelope import Envelope, QUOTE


# --------------------------------------------- the documented flags exist

def _documented_flags(mod) -> set[str]:
    """Long options appearing in a module's own usage examples."""
    return set(re.findall(r"(?<![\w-])--([a-z][a-z0-9-]*)", mod.__doc__ or ""))


def _parser_flags(mod) -> set[str]:
    """Long options the parser actually defines, read from add_argument()."""
    src = pathlib.Path(mod.__file__).read_text(encoding="utf-8")
    return set(re.findall(r'add_argument\(\s*"--([a-z][a-z0-9-]*)"', src))


def test_every_flag_the_docstring_advertises_is_accepted():
    """`--log` was in the usage block for as long as the file existed and
    never reached the parser. A docstring that tells you to run a command
    which exits 2 is worse than no docstring."""
    missing = _documented_flags(parlay_ws) - _parser_flags(parlay_ws)
    assert not missing, f"documented but unparseable: {sorted(missing)}"


def test_log_is_one_of_them():
    assert "log" in _parser_flags(parlay_ws)


# ------------------------------------------------ the shutdown drain is bounded

def test_a_conflating_drain_blocks_forever_when_nothing_more_arrives():
    """States the hazard the shutdown path has to work around.

    drain() waits for at least one NEW update. That is correct for a live
    consumer and fatal at shutdown: the stream has already stopped, so nothing
    will ever arrive.
    """
    async def go():
        sub = Bus().subscribe_latest("t")
        with pytest.raises((asyncio.TimeoutError, TimeoutError)):
            await asyncio.wait_for(sub.drain(), timeout=0.1)

    asyncio.run(go())


def test_the_bounded_drain_still_collects_what_is_pending():
    """The bound must not cost the last second of a session."""
    import time

    async def go():
        bus = Bus()
        sub = bus.subscribe_latest("t")
        bus.publish(Envelope(venue="parlayapi", kind=QUOTE, venue_id="m1",
                             payload={"book": "dk"},
                             source_ts=time.time(), ingest_ts=time.time()))
        got = await asyncio.wait_for(sub.drain(), timeout=2.0)
        assert len(got) == 1

    asyncio.run(go())


def test_the_shutdown_path_uses_a_timeout():
    """Read from the source, because the hang only shows on a clean exit with
    an empty backlog -- exactly the case a happy-path run never reaches."""
    src = pathlib.Path(parlay_ws.__file__).read_text(encoding="utf-8")
    tail = src.split("finally:")[-1]
    assert "wait_for(log_sub.drain()" in tail, (
        "an unbounded drain here hangs the process instead of exiting at "
        "--seconds")
    assert "TimeoutError" in tail


def test_the_log_is_closed_on_the_way_out():
    src = pathlib.Path(parlay_ws.__file__).read_text(encoding="utf-8")
    assert "log.close()" in src.split("finally:")[-1]


# ------------------------------------------------------ what it writes down

def test_an_appended_envelope_is_readable_by_venue_freshness(tmp_path):
    """End to end, without a network: the writer and the health check have to
    agree on the format, and venue_freshness reads ingest_ts out of the last
    line."""
    import time

    from shared import eventlog

    log = eventlog.EventLog(root=tmp_path)
    log.append(Envelope(venue="parlayapi", kind=QUOTE, venue_id="m1",
                        payload={"book": "dk"},
                        source_ts=time.time(), ingest_ts=time.time()))
    log.close()

    rows = eventlog.venue_freshness(tmp_path)
    assert [r["venue"] for r in rows] == ["parlayapi"]
    assert rows[0]["from_mtime"] is False
    assert rows[0]["age_h"] < 0.01



