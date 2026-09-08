"""A collector that stopped collecting must not exit 0.

The rule arrived one module at a time, which is the mistake this file exists to
stop repeating:

  * parlay_ws --log got an exit status, then it turned out to be unreachable on
    the Ctrl+C path that is the only way an unbounded session ends;
  * run/stream.py -- the HEADLESS one, the one that runs unattended with nobody
    reading its stdout -- had no exit status at all, and its event-log append
    was unguarded, so a write failure killed the consumer task while the
    sockets stayed up, the status line kept printing, and the process exited 0;
  * kalshi_ws had the identical unguarded append.

Fixing the hand-run tool first and the unattended one third is exactly
backwards, and the test at the bottom is the guard on the FOURTH one.
"""

import asyncio
import pathlib
import re

import pytest

from run import stream


ROOT = pathlib.Path(__file__).resolve().parents[1]


# --------------------------------------------------- the headless collector

@pytest.fixture()
def streamer(monkeypatch):
    s = stream.Streamer(["baseball_mlb"])

    class _Log:
        written = 0

        def append(self, env):
            raise OSError(28, "No space left on device")

        def close(self):
            pass

    monkeypatch.setattr(s, "log", _Log())
    return s


_seq = iter(range(1, 1_000_000))


def env(venue="parlayapi"):
    """A DISTINCT quote each time.

    The collector suppresses a quote identical to the last one written for the
    same priced thing -- 72.9% of live rows are exactly that -- so five copies
    of one envelope now reach the writer once, and a test about drop-counting
    would be measuring the deduplicator instead.
    """
    import time

    from shared.envelope import QUOTE, Envelope

    n = next(_seq)
    return Envelope(venue=venue, kind=QUOTE, venue_id=f"m{n}",
                    payload={"line": 0.5, "over_american": -100 - n,
                             "under_american": 100},
                    source_ts=time.time(), ingest_ts=time.time())


def test_a_healthy_session_has_not_failed():
    assert stream.Streamer(["baseball_mlb"]).failed is False


def test_a_dropped_event_is_a_failure():
    s = stream.Streamer(["baseball_mlb"])
    s.dropped_disk = 1
    assert s.failed is True


def test_a_halted_session_is_a_failure():
    """Halted means the disk guard stopped writes. Sockets stay up and the
    status line keeps printing, which is precisely why the exit code has to
    say something."""
    s = stream.Streamer(["baseball_mlb"])
    s.halted = True
    assert s.failed is True


async def _drive(streamer, n):
    """Start the consumer, THEN publish.

    _log_consumer subscribes inside the task, so anything published before it
    runs has no subscriber and is simply not delivered.
    """
    task = asyncio.create_task(streamer._log_consumer())
    await asyncio.sleep(0)                 # let it subscribe
    for _ in range(n):
        streamer.bus.publish(env())
    await asyncio.sleep(0.05)
    task.cancel()


def test_a_write_failure_halts_rather_than_killing_the_consumer(streamer):
    """An unguarded append killed the task and nothing was watching it."""
    asyncio.run(_drive(streamer, 1))
    assert streamer.halted is True
    assert streamer.write_error is not None
    assert streamer.dropped_disk == 1
    assert streamer.failed is True


def test_the_consumer_survives_to_keep_counting(streamer):
    """After halting it must still drain, or the drop count is a lower bound
    that stops rising and the report understates the damage."""
    asyncio.run(_drive(streamer, 5))
    assert streamer.dropped_disk == 5


def test_the_report_names_the_write_error(streamer, capsys):
    streamer.write_error = OSError(28, "No space left on device")
    streamer.dropped_disk = 3
    streamer.report()
    out = capsys.readouterr().out
    assert "DROPPED (disk): 3" in out
    assert "No space left" in out


# ------------------------------------------- the whole class, not instances

ENTRY_POINTS = [
    ("run/stream.py", "main"),
    ("prediction/parlay_ws.py", "_main"),
    ("prediction/kalshi_ws.py", "_main"),
]


@pytest.mark.parametrize("path,fn", ENTRY_POINTS)
def test_the_entry_point_declares_an_exit_status(path, fn):
    src = (ROOT / path).read_text(encoding="utf-8")
    assert re.search(rf"^def {fn}\([^)]*\)\s*->\s*int:", src, re.M), (
        f"{path}:{fn} does not return a status, so a failed collection "
        f"cannot be distinguished from a successful one")


@pytest.mark.parametrize("path,fn", ENTRY_POINTS)
def test_the_status_reaches_the_process(path, fn):
    src = (ROOT / path).read_text(encoding="utf-8")
    tail = src.split('if __name__ == "__main__":')[-1]
    assert "SystemExit" in tail, (
        f"{path} discards {fn}()'s return value, so the process exits 0 "
        f"whatever happened")


@pytest.mark.parametrize("path,fn", ENTRY_POINTS)
def test_cancellation_is_caught_alongside_keyboard_interrupt(path, fn):
    """On 3.11+ asyncio.Runner delivers Ctrl+C as a CANCELLATION of the main
    task. Catching only KeyboardInterrupt is how parlay_ws's exit status went
    missing on the only path it was ever used on."""
    src = (ROOT / path).read_text(encoding="utf-8")
    assert re.search(r"except \((?:KeyboardInterrupt, asyncio\.CancelledError|"
                     r"asyncio\.CancelledError, KeyboardInterrupt)\)", src), (
        f"{path} does not catch CancelledError beside KeyboardInterrupt")


def test_every_event_log_append_in_a_collector_is_guarded():
    """The FOURTH one. An unguarded log.append inside a long-running consumer
    kills its task silently, and nothing downstream notices: the sockets stay
    up and the process still exits 0."""
    offenders = []
    for path, _fn in ENTRY_POINTS:
        src = (ROOT / path).read_text(encoding="utf-8")
        for m in re.finditer(r"^(\s*)(?:self\.)?log\.append\(", src, re.M):
            line_no = src[:m.start()].count("\n") + 1
            # Guarded means the append sits inside a try whose body it is.
            before = src[:m.start()].rstrip().splitlines()[-1].strip()
            if not before.startswith("try:"):
                offenders.append(f"{path}:{line_no}")
    assert not offenders, f"unguarded log.append in a collector: {offenders}"
