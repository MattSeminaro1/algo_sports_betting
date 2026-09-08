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


def _code(mod) -> str:
    """Source with comment lines removed.

    These tests read the source because the behaviour they pin only appears at
    runtime in a live session. Comments here EXPLAIN the discarded designs by
    name, so matching raw text finds the prose rather than the code.
    """
    return "\n".join(
        l for l in pathlib.Path(mod.__file__).read_text(encoding="utf-8")
        .splitlines() if not l.strip().startswith("#"))


def test_every_flag_the_docstring_advertises_is_accepted():
    """`--log` was in the usage block for as long as the file existed and
    never reached the parser. A docstring that tells you to run a command
    which exits 2 is worse than no docstring."""
    missing = _documented_flags(parlay_ws) - _parser_flags(parlay_ws)
    assert not missing, f"documented but unparseable: {sorted(missing)}"


def test_log_is_one_of_them():
    assert "log" in _parser_flags(parlay_ws)


# ------------------------------------------------ the shutdown drain is bounded

# ------------------------------------- 1013 means two opposite things

class _Closed(Exception):
    def __init__(self, code):
        self.code = code


class TestResyncIsNotRefusal:
    """Close 1013 carries "Current snapshot unavailable. Reconnect to
    reconcile." in BOTH cases, and reading it as one thing was wrong twice.

    On a session that carried frames it is a snapshot rebuild and the message
    means what it says. On one that never did, it is the key being turned away.
    The backoffs are opposite -- 2s against 120s -- so conflating them costs
    either the data or the cap.
    """

    def _ws(self, session_frames):
        w = parlay_ws.ParlayWS("baseball_mlb", api_key="k")
        w.session_frames = session_frames
        return w

    @pytest.mark.parametrize("frames,expect_short", [(5, True), (0, False)])
    def test_the_delay_follows_whether_the_session_worked(self, monkeypatch,
                                                          frames, expect_short):
        w = self._ws(frames)
        slept = []

        async def fake_sleep(d):
            slept.append(d)
            raise asyncio.CancelledError      # one pass, then stop

        async def boom(deadline=None):
            raise _Closed(1013)

        monkeypatch.setattr(parlay_ws.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(w, "_session", boom)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(w.run())

        assert slept, "it never backed off at all"
        # Jitter is 0.8-1.2x, so compare against the band rather than a point.
        if expect_short:
            assert slept[0] <= parlay_ws.RESYNC_BACKOFF_S * 1.2
            assert w.resyncs == 1 and w.cap_hits == 0
        else:
            assert slept[0] >= parlay_ws.CAP_BACKOFF_S * 0.8
            assert w.cap_hits == 1 and w.resyncs == 0

    def test_a_resync_does_not_escalate(self, monkeypatch):
        """The server asks again on its own schedule; each request is a fresh
        instruction, not a failure to climb away from. Escalating turned a
        routine reconnect into a widening gap in that sport."""
        w = self._ws(5)
        slept = []

        async def fake_sleep(d):
            slept.append(d)
            if len(slept) >= 4:
                raise asyncio.CancelledError

        async def boom(deadline=None):
            w.session_frames = 5          # every session carries frames
            raise _Closed(1013)

        monkeypatch.setattr(parlay_ws.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(w, "_session", boom)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(w.run())

        assert max(slept) <= parlay_ws.RESYNC_BACKOFF_S * 1.2, slept

    def test_an_ordinary_disconnect_still_escalates(self, monkeypatch):
        """Only 1013-after-frames is exempt; a normal drop still backs off."""
        w = self._ws(5)
        slept = []

        async def fake_sleep(d):
            slept.append(d)
            if len(slept) >= 4:
                raise asyncio.CancelledError

        async def boom(deadline=None):
            raise _Closed(1006)

        monkeypatch.setattr(parlay_ws.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(w, "_session", boom)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(w.run())

        assert slept[-1] > slept[0]

    def test_session_frames_resets_so_a_dead_session_is_not_credited(self):
        """It counts THIS session. Using the lifetime `frames` would mean a
        socket that worked once could never be recognised as refused again."""
        src = pathlib.Path(parlay_ws.__file__).read_text(encoding="utf-8")
        body = src.split("async def _session", 1)[1][:900]
        assert "self.session_frames = 0" in body


def test_a_conflating_drain_blocks_forever_when_nothing_more_arrives():
    """Why the log does not use a conflating subscription's drain().

    It waits for at least one NEW update -- right for a live consumer, fatal
    at shutdown: the stream has already stopped, so nothing will ever arrive
    and the process hangs past --seconds instead of exiting.
    """
    async def go():
        sub = Bus().subscribe_latest("t")
        with pytest.raises((asyncio.TimeoutError, TimeoutError)):
            await asyncio.wait_for(sub.drain(), timeout=0.1)

    asyncio.run(go())


def test_the_shutdown_drain_cannot_block():
    """get_nowait in a loop -- no timeout to tune and no way to hang."""
    code = _code(parlay_ws)
    tail = code.split("finally:")[-1]
    assert "drain_now()" in tail
    assert "await" not in tail.split("log.close()")[0], (
        "the shutdown drain must not await anything")
    assert "queue.get_nowait()" in code


def test_the_writer_task_is_cancelled_on_the_way_out():
    code = _code(parlay_ws)
    assert "persist_task.cancel()" in code.split("finally:")[-1]


def test_a_dead_writer_is_reported():
    """A bare create_task is only weakly referenced, and an exception out of
    log.append would kill the writer silently -- the session keeps streaming,
    keeps nothing, and still prints a healthy frame count."""
    src = pathlib.Path(parlay_ws.__file__).read_text(encoding="utf-8")
    assert "add_done_callback" in src
    assert "event-log writer died" in src


def test_the_log_is_closed_on_the_way_out():
    src = pathlib.Path(parlay_ws.__file__).read_text(encoding="utf-8")
    assert "log.close()" in src.split("finally:")[-1]


# --------------------------------------------- the log must not be conflated

def test_the_log_subscribes_unconflated():
    """subscribe_latest REPLACES the pending envelope for a market and books
    the loss as `dropped`. The first version used it and threw away 557 of
    1,318 rows in one 30-second session.

    That contradicts eventlog.py's first line -- "every message we ever
    received, replayable" -- and makes replay unable to reproduce what the
    system knew and when, which is the whole reason the log exists.
    """
    code = _code(parlay_ws)
    log_block = code.split("if args.log:")[1].split("seen = ")[0]
    assert "subscribe_all" in log_block
    assert "subscribe_latest" not in log_block


def test_a_conflating_subscription_really_does_drop():
    """States the property the choice above turns on, so the reasoning is
    checked rather than asserted."""
    import time

    async def go():
        bus = Bus()
        latest = bus.subscribe_latest("conflating")
        every = bus.subscribe_all("unconflated")
        for i in range(3):
            bus.publish(Envelope(venue="parlayapi", kind=QUOTE, venue_id="m1",
                                 payload={"line": i}, source_ts=time.time(),
                                 ingest_ts=time.time()))
        assert latest.backlog == 1 and latest.dropped == 2
        assert every.backlog == 3 and every.dropped == 0

    asyncio.run(go())


def test_every_published_envelope_reaches_the_queue():
    import time

    async def go():
        bus = Bus()
        sub = bus.subscribe_all("eventlog")
        for i in range(50):
            bus.publish(Envelope(venue="parlayapi", kind=QUOTE,
                                 venue_id=f"m{i % 5}", payload={"line": i},
                                 source_ts=time.time(), ingest_ts=time.time()))
        drained = []
        while not sub.queue.empty():
            drained.append(sub.queue.get_nowait())
        assert len(drained) == 50          # 50 updates over 5 markets, all kept

    asyncio.run(go())


# ------------------------------------------- a broken writer must stay loud

class _StubWS:
    """A ParlayWS that publishes N envelopes and returns."""

    def __init__(self, bus, n):
        self.bus, self.n = bus, n

    async def run(self, seconds=None):
        import time as _t

        for i in range(self.n):
            self.bus.publish(Envelope(venue="parlayapi", kind=QUOTE,
                                      venue_id=f"m{i}", payload={"line": i},
                                      source_ts=_t.time(), ingest_ts=_t.time()))
            await asyncio.sleep(0)

    def report(self):
        print("--- stub report ---")


def _run_amain(monkeypatch, tmp_path, capsys, append_raises, n=200):
    """Drive _amain with a stub stream and a possibly-broken event log."""
    from shared import eventlog

    class _Log:
        def __init__(self, *a, **kw):
            self.written, self.closed = 0, False

        def append(self, env):
            if append_raises:
                raise OSError(28, "No space left on device")
            self.written += 1

        def close(self):
            self.closed = True

    made = {}

    def _factory(*a, **kw):
        made["log"] = _Log()
        return made["log"]

    monkeypatch.setattr(eventlog, "EventLog", _factory)
    monkeypatch.setattr(parlay_ws, "ParlayWS",
                        lambda sport, bus=None, event_ids=(): _StubWS(bus, n))

    class Args:
        sport, seconds, event, show, log = "baseball_mlb", 1.0, None, 0, True

    rc = asyncio.run(parlay_ws._amain(Args()))
    return rc, made.get("log"), capsys.readouterr().out


def test_a_broken_log_still_closes_and_reports(monkeypatch, tmp_path, capsys):
    """The write failure used to propagate out of the SHUTDOWN drain, inside
    `finally` -- so log.close(), the "logged N" line and ws.report() were all
    skipped and a disk-full session ended on a traceback with no report."""
    rc, log, out = _run_amain(monkeypatch, tmp_path, capsys, append_raises=True)
    assert log.closed is True
    assert "logged" in out
    assert "stub report" in out


def test_a_broken_log_exits_non_zero(monkeypatch, tmp_path, capsys):
    """A session asked to log that logged nothing must not report success."""
    rc, _log, _out = _run_amain(monkeypatch, tmp_path, capsys,
                                append_raises=True)
    assert rc == 1


# ----------------------------------------- the status must survive Ctrl+C

def test_the_exit_status_survives_a_cancelled_session(monkeypatch, tmp_path,
                                                      capsys):
    """THE PATH THE FEATURE ACTUALLY USES.

    --seconds defaults to None, so a real --log session ends on Ctrl+C -- and
    on 3.11+ asyncio.Runner handles SIGINT by CANCELLING the main task, so
    ws.run raises CancelledError rather than KeyboardInterrupt. The finally
    ran and printed the loss correctly, then the exception propagated and the
    `return 1` was never reached: the process exited 0 having logged nothing.

    The earlier tests all passed because they call _amain directly with
    seconds=1.0 and never exercise cancellation.
    """
    from shared import eventlog

    class _Log:
        def append(self, env):
            raise OSError(28, "No space left on device")

        def close(self):
            pass

    class _Cancelled:
        def __init__(self, bus, *a, **kw):
            self.bus = bus

        async def run(self, seconds=None):
            import time as _t

            self.bus.publish(Envelope(venue="parlayapi", kind=QUOTE,
                                      venue_id="m1", payload={},
                                      source_ts=_t.time(), ingest_ts=_t.time()))
            await asyncio.sleep(0)
            raise asyncio.CancelledError()      # what Ctrl+C delivers

        def report(self):
            pass

    monkeypatch.setattr(eventlog, "EventLog", lambda *a, **kw: _Log())
    monkeypatch.setattr(parlay_ws, "ParlayWS",
                        lambda sport, bus=None, event_ids=(): _Cancelled(bus))
    monkeypatch.setattr(parlay_ws.sys, "argv",
                        ["parlay_ws", "--sport", "baseball_mlb", "--log"])

    rc = parlay_ws._main()
    assert rc == 1, "a cancelled session that logged nothing exited 0"
    assert "LOST" in capsys.readouterr().out


def test_a_cancelled_session_that_logged_fine_exits_zero(monkeypatch, tmp_path,
                                                         capsys):
    """Ctrl+C is the normal way to end an unbounded session -- it must not be
    an error on its own."""
    from shared import eventlog

    class _Log:
        def append(self, env):
            pass

        def close(self):
            pass

    class _Cancelled:
        def __init__(self, bus, *a, **kw):
            self.bus = bus

        async def run(self, seconds=None):
            await asyncio.sleep(0)
            raise asyncio.CancelledError()

        def report(self):
            pass

    monkeypatch.setattr(eventlog, "EventLog", lambda *a, **kw: _Log())
    monkeypatch.setattr(parlay_ws, "ParlayWS",
                        lambda sport, bus=None, event_ids=(): _Cancelled(bus))
    monkeypatch.setattr(parlay_ws.sys, "argv",
                        ["parlay_ws", "--sport", "baseball_mlb", "--log"])

    assert parlay_ws._main() == 0


def test_a_working_log_exits_zero(monkeypatch, tmp_path, capsys):
    rc, log, out = _run_amain(monkeypatch, tmp_path, capsys,
                              append_raises=False)
    assert rc == 0 and log.written > 0
    assert "LOST" not in out


def test_lost_envelopes_are_counted_and_named(monkeypatch, tmp_path, capsys):
    """Once the log is broken the queue is drained and DISCARDED, to bound
    memory on an unbounded subscription -- which is only honest because the
    loss is counted and printed."""
    rc, _log, out = _run_amain(monkeypatch, tmp_path, capsys,
                               append_raises=True, n=50)
    assert "LOST" in out
    assert "No space left" in out


def test_the_queue_does_not_grow_without_bound_after_a_failure(monkeypatch,
                                                              tmp_path,
                                                              capsys):
    """subscribe_all is unbounded: leaving it to fill costs ~519 bytes an
    envelope, about 140MB/hour at the measured rate, and --seconds defaults
    to None."""
    rc, _log, out = _run_amain(monkeypatch, tmp_path, capsys,
                               append_raises=True, n=500)
    import re as _re

    lost = int(_re.search(r"LOST ([\d,]+)", out).group(1).replace(",", ""))
    assert lost >= 500          # drained and discarded, not retained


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





