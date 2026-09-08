"""ParlayAPI odds WebSocket: streamed book prices onto the bus.

    python -m prediction.parlay_ws --sport baseball_mlb --seconds 60
    python -m prediction.parlay_ws --sport basketball_wnba --log

Replaces the paid /props poll for live use. Polling cost 9 credits a shot and
was measured at 675 credits to follow one 2.5h game at the two-minute cadence
live lines demand -- two thirds of the old monthly budget for a single game,
and still two minutes behind the price. Streaming costs no credits per frame
(Business tier and above) and delivers within the tier's coalesce window.

Feeds Envelopes onto the bus; it does not own state or make decisions, the same
separation kalshi_ws keeps. That is what lets the same downstream code run off
replayed history.

WHAT THE FEED GIVES US THAT POLLING DID NOT
-------------------------------------------
`price_age_s` and `line_changed_at_ms` arrive as fields rather than being
inferred. Age was the number that decided whether an in-play quote meant
anything, and it was being reconstructed from a REST `age_seconds` that was
often twenty minutes stale.

CONNECTION LIMITS
-----------------
The cap is CONCURRENT ("max simultaneous push-stream connections per API key"),
100 on Business -- not a monthly allowance. Hitting it returns close code 4002
and refuses NEW connections; existing ones keep streaming.

1013 MEANS TWO OPPOSITE THINGS, AND THE SESSION TELLS YOU WHICH
--------------------------------------------------------------
Close 1013 carries "Current snapshot unavailable. Reconnect to reconcile." in
both cases, and reading it as one thing has now been wrong twice.

  * ON A SESSION THAT WAS CARRYING FRAMES it is a snapshot rebuild, and the
    instruction is meant literally: reconnect, promptly. This is ROUTINE and
    frequent -- 182 of them in 28 minutes across 24 sockets.
  * ON A SESSION THAT NEVER CARRIED ONE it is a refusal: this key already has a
    live push-stream session, or the cap is full. Measured with the collector
    holding 11 sockets, a second process opened baseball_mlb (HELD) and
    soccer_england_premier_league (NOT held) and both were turned away
    identically, taking zero rows -- so the whole additional session is
    refused, not the duplicated subscription.

`session_frames` is what separates them, and the backoffs are opposite:
2 seconds for a resync, 120 for a refusal. Getting this backwards cost 120s of
a sport every time the server asked for a routine reconnect, which is why only
11-16 of 24 sockets were ever connected at once -- most were sitting out a
backoff they had been told not to take.

A resync also does not ESCALATE. The server asks again on its own schedule and
each request is a fresh instruction, not a failure to climb away from.

IT IS NOT A LOW CONNECTION CEILING
----------------------------------
Worth stating because the symptom looks exactly like one. Measured 2026-09-07
from the collector's log: opening 24 sockets on one key, ALL TWENTY-FOUR
connected. The cap is comfortably above the set we dial.

ONE COLLECTOR PER KEY
---------------------
Follows from the refusal case above. A hand-run alongside the service measures
its own refusal and nothing else -- see run/stream.py's header, and the lock in
run.stream that now enforces it.

4002 is therefore not an ordinary failure and must not be retried on the normal
schedule: it means the cap is already full, and a server only notices a dead
client when a heartbeat times out (~30s), so a fast retry stacks ghost
connections against the very limit it is waiting on. It gets its own long
backoff. Jitter is applied throughout so that several clients restarting
together -- after a reboot, say -- do not dial in lockstep.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from typing import Iterable

from shared.bus import Bus
from shared.config import get_parlay_api_key
from shared.envelope import HEARTBEAT, QUOTE, make

VENUE = "parlayapi"
WS_BASE = "wss://parlay-api.com/v1/ws/odds"

# 4002 = concurrent-connection cap reached. Backing off in seconds would keep
# the cap full; wait long enough for the server's heartbeat timeout to reap the
# dead slots.
CAP_BACKOFF_S = 120.0
# Refusals that mean "this key is already streaming elsewhere / no capacity",
# as opposed to a socket that simply dropped. Both need the long backoff.
# 1013 is the one observed in practice; 4002 is the documented one.
REFUSAL_CODES = frozenset({4002, 1013})
# 1013 carries BOTH meanings, told apart by whether the session ever carried a
# frame -- see run(). On a working session it is a snapshot rebuild and the
# message says "Reconnect to reconcile", so reconnect, promptly. Jittered by
# the caller, and short enough that a resync costs a beat rather than a gap.
RESYNC = 1013
RESYNC_BACKOFF_S = 2.0
MAX_BACKOFF_S = 60.0
# Their heartbeat is every 30s. Two missed heartbeats means the link is gone
# even if the socket has not noticed.
SILENCE_TIMEOUT_S = 75.0


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class ParlayWS:
    """One sport's odds stream, published as Envelopes."""

    def __init__(self, sport: str, bus: Bus | None = None,
                 api_key: str | None = None, event_ids: Iterable[str] = ()):
        self.sport = sport
        self.bus = bus
        self.api_key = api_key or get_parlay_api_key()
        if not self.api_key:
            raise RuntimeError(
                "No ParlayAPI key. Set PARLAY_API_KEY or add "
                '"parlay_api_key" to config.local.json.')
        self.event_ids = list(event_ids)
        self.connected = False
        self.frames = 0
        self.rows = 0
        self.published = 0
        self.heartbeats = 0
        self.arbs = 0
        self.by_type: dict[str, int] = {}
        self.last_frame_at: float | None = None
        self.cap_hits = 0
        self.resyncs = 0
        self.session_frames = 0
        # Close codes seen, counted. A socket that connects, is closed, and
        # reconnects looks identical to a healthy one in `connected` and in the
        # frame count -- both sample the moment, not the history. Measured
        # 2026-09-07: baseball_mlb, americanfootball_nfl, ncaaf and tennis each
        # cycled on 1013 "Current snapshot unavailable" and published ZERO rows
        # across 90s, while the collector reported 11/11 connected and exited
        # 0. Counting the closes is what makes that sayable.
        self.closes: dict[object, int] = {}

    @property
    def url(self) -> str:
        return f"{WS_BASE}/{self.sport}?apiKey={self.api_key}"

    # ---------------------------------------------------------------- rows
    def _publish_rows(self, rows, kind_hint: str) -> None:
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            self.rows += 1
            player = r.get("player")
            market = r.get("market_key")
            book = r.get("bookmaker")
            if not market or not book:
                continue
            # venue_id identifies the priced thing. THE SPORT IS PART OF THAT
            # IDENTITY: without it every sport collides on keys like
            # "bovada||h2h|None" -- a game line carries no player -- so a
            # conflating subscriber keeps ONE of them and silently discards the
            # rest. Tolerable at four sports, actively wrong at twenty-four.
            line = r.get("line")
            vid = f"{self.sport}|{book}|{player or ''}|{market}|{line}"

            # The feed times the PRICE; the envelope's ingest_ts times US.
            # Keeping them apart is what makes staleness measurable rather
            # than assumed -- see shared/envelope.
            src = _f(r.get("last_update"))
            source_ts = src / 1000.0 if src and src > 1e11 else src

            if self.bus is not None:
                self.bus.publish(make(
                    VENUE, QUOTE, vid,
                    {"book": book, "player": player, "market": market,
                     # Which subscription this came from. The event log's
                     # partitions are per VENUE, and all sports share the
                     # "parlayapi" venue, so without this field a captured row
                     # cannot be attributed to a sport at all -- "is tennis
                     # being captured?" was unanswerable from the archive.
                     "sport": self.sport,
                     "line": _f(line),
                     "over_american": r.get("over_price"),
                     "under_american": r.get("under_price"),
                     "price_age_s": _f(r.get("price_age_s")),
                     "line_changed_at_ms": r.get("line_changed_at_ms"),
                     # Forwarded so consumers can drop the DFS sites. The feed
                     # carries PrizePicks, Underdog and Betr alongside real
                     # books, and pricing a PrizePicks line against another
                     # flat-payout pick'em is circular -- it measures agreement
                     # between two houses using the same trick, not a fair
                     # value. The REST path has always filtered these.
                     "is_dfs_flat_payout": bool(r.get("is_dfs_flat_payout")),
                     "commence_time": r.get("commence_time"),
                     "event_id": r.get("canonical_event_id"),
                     "home_team": r.get("home_team"),
                     "away_team": r.get("away_team"),
                     "frame": kind_hint},
                    source_ts=source_ts,
                    market_key=f"{player or ''}|{market}"))
                self.published += 1

    def handle(self, frame: dict) -> None:
        t = str(frame.get("type") or "?")
        self.by_type[t] = self.by_type.get(t, 0) + 1
        self.frames += 1
        self.session_frames += 1
        self.last_frame_at = time.time()

        if t == "heartbeat":
            self.heartbeats += 1
            if self.bus is not None:
                self.bus.publish(make(VENUE, HEARTBEAT, self.sport,
                                      {"at": time.time()}))
            return
        if t == "arb_flagged":
            self.arbs += 1
        data = frame.get("data")
        if isinstance(data, dict):
            data = [data]
        self._publish_rows(data, t)

    # ------------------------------------------------------------- session
    async def _session(self, deadline: float | None = None) -> None:
        import websockets

        async with websockets.connect(self.url, max_size=16 * 1024 * 1024,
                                      ping_interval=20, ping_timeout=20) as ws:
            self.connected = True
            # Reset per SESSION. Whether this session ever carried a frame is
            # what separates "the server wants a resync" from "the server will
            # not have us" -- see run().
            self.session_frames = 0
            self.last_frame_at = time.time()
            print(f"  parlay ws connected: {self.sport}")
            for eid in self.event_ids:
                await ws.send(json.dumps({"type": "subscribe",
                                          "event_id": eid}))
                print(f"    subscribed to event {eid}")
            while True:
                # A healthy session never returns on its own, so --seconds has
                # to be enforced INSIDE the read loop; checking only between
                # sessions meant the deadline never fired while the feed was
                # working, which is exactly when it should.
                budget = SILENCE_TIMEOUT_S
                if deadline is not None:
                    left = deadline - time.time()
                    if left <= 0:
                        return
                    budget = min(budget, left)
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=budget)
                except asyncio.TimeoutError:
                    if deadline is not None and time.time() >= deadline:
                        return
                    # Their heartbeat is 30s; two missed means the link is dead
                    # even though the socket has not said so. Dropping out here
                    # turns a silent feed into a reconnect.
                    raise RuntimeError(
                        f"no frame for {SILENCE_TIMEOUT_S:.0f}s (heartbeat is "
                        f"30s) -- treating the link as dead")
                try:
                    frame = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(frame, dict):
                    self.handle(frame)

    async def run(self, max_attempts: int | None = None,
                  seconds: float | None = None) -> None:
        """Stay connected. Backoff is capped, jittered, and reset on success."""
        started = time.time()
        deadline = (started + seconds) if seconds is not None else None
        delay, attempt = 1.0, 0
        while max_attempts is None or attempt < max_attempts:
            if deadline is not None and time.time() >= deadline:
                return
            attempt += 1
            try:
                await self._session(deadline)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.connected = False
                code = getattr(e, "code", None)
                key = code if code is not None else type(e).__name__
                self.closes[key] = self.closes.get(key, 0) + 1
                worked = self.session_frames > 0
                if code == RESYNC and worked:
                    # THE SERVER IS ASKING FOR A RECONNECT, not refusing one.
                    # "Current snapshot unavailable. Reconnect to reconcile."
                    # arrives on a session that has been happily carrying
                    # frames -- it is a snapshot rebuild, and the instruction
                    # in the message is meant literally.
                    #
                    # Treating it as a refusal cost 120s of that sport every
                    # time it happened: measured 2026-09-07, 182 of these in 28
                    # minutes across 24 sockets, with only 11-16 connected at
                    # any moment because most were sitting out a backoff they
                    # had been told not to take.
                    self.resyncs += 1
                    delay = RESYNC_BACKOFF_S
                elif code in REFUSAL_CODES:
                    # Same code, opposite meaning: a session that never carried
                    # a frame was not asked to reconcile, it was turned away --
                    # this key is already streaming elsewhere, or the cap is
                    # full. Retrying soon keeps it that way, because our own
                    # dead slots are counted until the ~30s heartbeat reaps
                    # them, so a fast retry stacks ghosts against the limit it
                    # is waiting on.
                    self.cap_hits += 1
                    delay = CAP_BACKOFF_S
                    print(f"  parlay ws REFUSED ({code}): this key is already "
                          f"streaming, or the cap is full. Waiting {delay:.0f}s "
                          f"rather than retrying into it.")
                else:
                    print(f"  parlay ws disconnected "
                          f"({type(e).__name__}: {str(e)[:120]}); "
                          f"retry in {delay:.0f}s")
                # Jitter so that several clients restarting together do not
                # dial in lockstep.
                await asyncio.sleep(delay * (0.8 + 0.4 * random.random()))
                # The NEXT delay. A resync does not escalate: the server will
                # ask again on its own schedule and each request is a fresh
                # instruction, not a failure to climb away from.
                if code == RESYNC and worked:
                    delay = RESYNC_BACKOFF_S
                elif code in REFUSAL_CODES:
                    delay = CAP_BACKOFF_S
                else:
                    delay = min(delay * 2, MAX_BACKOFF_S)
            else:
                self.connected = False
                delay = 1.0

    def report(self) -> None:
        print(f"\n--- {self.sport}: {self.frames} frames, {self.rows} rows, "
              f"{self.published} published ---")
        for t, n in sorted(self.by_type.items(), key=lambda kv: -kv[1]):
            print(f"    {t:<16} {n}")
        if self.arbs:
            print(f"    arb_flagged frames: {self.arbs}")
        if self.cap_hits:
            print(f"    hit the concurrent cap {self.cap_hits} time(s)")
        if not self.frames:
            print("    NOTHING RECEIVED. Business tier or above is required "
                  "for /ws/odds; below that the connection is refused.")


async def _amain(args, state: dict | None = None) -> int:
    bus = Bus()
    ws = ParlayWS(args.sport, bus=bus, event_ids=args.event or ())

    # PERSISTENCE IS OPT-IN AND WAS UNREACHABLE.
    #
    # This module publishes onto the bus and owns no state, which is the right
    # separation -- but it left the stream with no way to write anything down.
    # The docstring at the top of this file has always shown `--log`, and the
    # parser never defined it: running the documented command exits 2.
    #
    # So a 45-second session produced 2,567 rows and zero bytes on disk, and
    # venue=parlayapi still read 71 hours silent immediately afterwards. Ticks
    # stream past once; anything not written down is gone, which is the whole
    # argument for the event log in the first place.
    # Supplied by _main so the OUTCOME SURVIVES THE EXIT PATH.
    #
    # Returning the exit code from here only worked for a --seconds-bounded
    # run. --seconds defaults to None, so a real --log session ends on Ctrl+C,
    # and on 3.11+ asyncio.Runner handles SIGINT by CANCELLING the main task:
    # `await ws.run(...)` raises CancelledError, the finally below runs and
    # prints the loss correctly, and then the exception propagates -- so the
    # `return` at the bottom is never reached and the process exited 0 having
    # logged nothing. The mode the module docstring documents is exactly this
    # one. A dict the caller holds is readable no matter how we leave.
    logged: dict = state if state is not None else {"n": 0, "lost": 0,
                                                    "error": None}
    persist_task = None
    if args.log:
        from shared.eventlog import EventLog

        log = EventLog()
        # subscribe_all, NOT subscribe_latest.
        #
        # A conflating subscription REPLACES the pending envelope for a market
        # and counts the loss as `dropped`. The first version used it and threw
        # away 557 of 1,318 rows in one 30-second session -- intermediate
        # quotes, gone and unrecoverable. That contradicts the first line of
        # eventlog.py ("every message we ever received, replayable") and makes
        # replay unable to reproduce what the system knew and when, which is
        # the entire reason the log exists. bus.py's own worked example names
        # its unbounded subscription "eventlog" for exactly this reason.
        #
        # Unbounded is the right risk here: the alternative to memory growth if
        # the writer stalls is silent data loss, and this is the archive.
        log_sub = bus.subscribe_all("eventlog")

        def drain_now() -> int:
            """Everything queued, without waiting for more to arrive.

            Never raises. A write failure here used to propagate: out of the
            persist task (killing the writer), and then again out of the
            SHUTDOWN drain inside `finally` -- which skipped log.close(), the
            "logged N" line and ws.report(), so a disk-full session ended on a
            traceback with no report at all.

            Once the log is broken the queue is drained and DISCARDED. The
            subscription is unbounded, so leaving it to fill costs ~519 bytes
            an envelope -- about 140 MB an hour at the measured rate, with
            --seconds defaulting to None. Discarding is honest here only
            because the count is reported and the exit status is non-zero.
            """
            n = 0
            while True:
                try:
                    env = log_sub.queue.get_nowait()
                except asyncio.QueueEmpty:
                    return n
                if logged["error"] is not None:
                    logged["lost"] += 1
                    continue
                try:
                    log.append(env)
                except Exception as e:  # noqa: BLE001
                    # The envelope is already off the queue: it is lost
                    # whatever happens, so count it rather than pretend.
                    logged["error"] = e
                    logged["lost"] += 1
                    print(f"    !! event-log writer failed: {e!r}")
                else:
                    n += 1

        async def persist():
            while True:
                await asyncio.sleep(1.0)
                logged["n"] += drain_now()

        persist_task = asyncio.create_task(persist())

        # A bare create_task is only weakly referenced, so a crash in the
        # writer would take it out silently -- the session would keep
        # streaming and keep nothing while ws.report() still printed a healthy
        # frame count. That is the "reports success while doing nothing" shape
        # this work keeps finding.
        def _died(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception() is not None:
                logged["error"] = logged["error"] or t.exception()
                print(f"    !! event-log writer died: {t.exception()!r}")

        persist_task.add_done_callback(_died)

    seen = {"n": 0}
    if args.show:
        sub = bus.subscribe_latest("parlay_ws_cli")

        async def show():
            while True:
                await asyncio.sleep(2.0)
                for env in await sub.drain():
                    p = env.payload
                    if p.get("book") is None:
                        continue
                    seen["n"] += 1
                    if seen["n"] <= args.show:
                        age = p.get("price_age_s")
                        print(f"    {p['book']:<12} {str(p.get('player'))[:20]:<20} "
                              f"{str(p.get('market'))[:24]:<24} "
                              f"{p.get('line')}  o={p.get('over_american')} "
                              f"u={p.get('under_american')}  "
                              f"age={age if age is not None else '?'}s  "
                              f"staleness={env.staleness():.1f}s")

        asyncio.create_task(show())

    try:
        await ws.run(seconds=args.seconds)
    except (KeyboardInterrupt, asyncio.CancelledError):
        # CancelledError is the Ctrl+C path on 3.11+: the Runner cancels the
        # main task rather than delivering KeyboardInterrupt into it. Caught
        # so the shutdown below is an ordinary end-of-session rather than an
        # unwinding one; `logged` still carries the outcome out either way.
        pass
    finally:
        # Drain what the writer has not picked up yet before closing, or the
        # last second of every session is lost on a clean exit.
        #
        # get_nowait() in a loop, so this cannot block. The earlier version
        # awaited ConflatingSubscription.drain(), which waits for at least one
        # NEW update -- right for a live consumer, fatal at shutdown: the
        # stream has already stopped, nothing will ever arrive, and the
        # process hung past --seconds instead of exiting.
        if args.log:
            if persist_task is not None:
                persist_task.cancel()
            logged["n"] += drain_now()
            try:
                log.close()
            except Exception as e:  # noqa: BLE001
                logged["error"] = logged["error"] or e
            print(f"    logged {logged['n']:,} envelopes to the event log")
            if logged["lost"]:
                print(f"    !! LOST {logged['lost']:,} envelopes: "
                      f"{logged['error']!r}")
            elif logged["error"] is not None:
                # Anything that set an error without losing an envelope --
                # a close() failure, say. Without this the process exits 1
                # with nothing on screen saying why, which is its own small
                # version of the silence this whole module keeps fixing.
                print(f"    !! event log did not close cleanly: "
                      f"{logged['error']!r}")
        ws.report()
    # A session asked to log that did not log must not exit 0. _main reads the
    # same dict, so this return is for direct callers; it is NOT the only way
    # the status escapes.
    return 1 if logged["error"] is not None else 0


def _main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="ParlayAPI odds websocket")
    ap.add_argument("--sport", default="baseball_mlb")
    ap.add_argument("--seconds", type=float, default=None)
    ap.add_argument("--event", action="append",
                    help="canonical_event_id to filter to (repeatable)")
    ap.add_argument("--show", type=int, default=0,
                    help="print the first N streamed quotes")
    ap.add_argument("--log", action="store_true",
                    help="persist every envelope, unconflated, to the event "
                         "log (data/events/date=*/venue=parlayapi/); without "
                         "this the session streams and keeps nothing")
    args = ap.parse_args()
    # The state dict lives HERE, so the exit status survives every way the
    # coroutine can end: a clean return, a KeyboardInterrupt, or the
    # CancelledError-then-KeyboardInterrupt that asyncio.Runner produces on
    # Ctrl+C. Reading a return value only covered the first of those, and
    # Ctrl+C is how the documented --log invocation actually ends.
    state: dict = {"n": 0, "lost": 0, "error": None}
    try:
        asyncio.run(_amain(args, state))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    return 1 if state["error"] is not None else 0


if __name__ == "__main__":
    raise SystemExit(_main())
