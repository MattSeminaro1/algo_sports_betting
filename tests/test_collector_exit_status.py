"""A collector that stopped collecting must not exit 0.

The rule arrived one module at a time, which is the mistake this file exists to
stop repeating:

  * parlay_ws --log got an exit status, then it turned out to be unreachable on
    the Ctrl+C path that is the only way an unbounded session ends;
  * run/stream.py -- the HEADLESS one, the one that ran unattended with nobody
    reading its stdout -- had no exit status at all, and its event-log append
    was unguarded, so a write failure killed the consumer task while the
    sockets stayed up, the status line kept printing, and the process exited 0;
  * kalshi_ws had the identical unguarded append.

Fixing the hand-run tool first and the unattended one third is exactly
backwards, and the test at the bottom is the guard on the FOURTH one.

run/stream.py itself is gone (retired 2026-09-15, its live-collector role
long since superseded by BoardLive.ParlaySocket) -- its own Streamer-specific
tests went with it. The generic, parametrized tests below still apply to the
two collectors that remain.
"""

import pathlib
import re

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]


# ------------------------------------------- the whole class, not instances

ENTRY_POINTS = [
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
