"""Headless ParlayAPI collector: every quote, into the append-only event log.

    python -m run.stream                                  # default sports
    python -m run.stream --sports baseball_mlb,americanfootball_nfl
    python -m run.stream --hours 8
    python -m run.stream --list                            # what is in season

Deliberately NOT part of run.collect. That one wires Kalshi and the DKeX
browser bridge together and needs a Kalshi private key and an open Chrome tab;
this needs an API key and a disk. Keeping them apart is what lets this run on a
free-tier VM with nothing else installed.

WHY THIS EXISTS
---------------
`quotes` in board.db is CURRENT STATE: one row per (player, market, line, book),
upserted. Every price change overwrites the one before it, so the question every
backtest asks -- "what were the books saying at 18:42?" -- has no answer.

Streaming data is write-once-or-lose-forever. ParlayAPI's historical endpoints
carry game-level closing lines (a few thousand rows per season, moneyline and
totals); player-prop tick history is not among them at any price. An hour not
captured is an hour that can never be recovered.

IT LOGS THE DFS BOOKS TOO, ON PURPOSE
-------------------------------------
`pickem_ui` drops PrizePicks, Pick6 and anything flagged is_dfs_flat_payout
before a quote reaches the pricing store. That is right for PRICING -- valuing a
PrizePicks line against a PrizePicks line is circular -- but it is a pricing
decision, and applying it on the capture path throws away the other half of
every future backtest. The PrizePicks line at 18:42 is exactly what the book
price at 18:42 has to be compared against.

So: nothing is filtered here. Filtering belongs where the data is USED.

MEASURED, 2026-09-03 23:00 (MLB finished, NFL pre-slate): a 2-minute run logged
6,637 quotes across 22 books. `sleeper` -- a DFS pick'em -- came through at
2,421 rows, but `prizepicks` did not appear at all, and no row carried
is_dfs_flat_payout. So the hope that one stream carries both sides is NOT yet
proven: PrizePicks is an active source on /bookmakers with a props endpoint,
and it sent nothing at this hour. Re-check during a live slate before relying
on it; if PrizePicks stays absent, the board scrape remains the only source of
the line side and the two have to be joined by timestamp.

RUNS ANYWHERE
-------------
No browser, no DataDome, no residential IP, no PrizePicks session. A websocket
and a key. That makes it the one piece of this system that can sit on a
free-tier VM and keep banking history while the laptop is off.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import json
import os
import shutil
import sys
import time
from pathlib import Path

from prediction.parlay_ws import ParlayWS
from shared.bus import Bus
from shared.envelope import HEARTBEAT, QUOTE
from shared.eventlog import EventLog

ROOT = Path(__file__).resolve().parent.parent

# Fallback only, used when the board cannot be read. The live set is computed
# by sports_for_board() -- see below -- because a hardcoded four was streaming
# MLB and NFL while TENNIS (785 board rows), CS2 (400) and UFC sat uncaptured.
DEFAULT_SPORTS = ("baseball_mlb", "americanfootball_nfl",
                  "americanfootball_ncaaf", "basketball_nba")

# Board league (period suffix already stripped) -> ParlayAPI sport key.
#
# Probed against the live /sports catalogue on 2026-09-07: 402 active sports.
# A None is a league the FEED does not carry, recorded with its reason so the
# same probe is not run twice -- the same discipline league_markets.py keeps
# for leagues with no book reference.
STREAM_SPORT_KEY: dict[str, str | None] = {
    "MLB": "baseball_mlb",
    "NFL": "americanfootball_nfl",
    "CFB": "americanfootball_ncaaf",
    "NBA": "basketball_nba",
    "NHL": "icehockey_nhl",
    "WNBA": "basketball_wnba",
    # Roll-up keys ("all competitions"), which is what the board means by these
    # names. 189 upcoming tennis events against 39 per-tour keys.
    "TENNIS": "tennis",
    "UFC": "mma_ufc",
    "BOXING": "boxing_boxing",
    # UPPERCASE keys throughout: base_league() upper-cases, so the board's
    # "LoL" arrives here as "LOL" and a mixed-case key silently misses.
    "CS2": "esports_cs2",
    "LOL": "esports_lol",
    "VAL": "esports_valorant",
    "KBO": "baseball_korea_professional_baseball",
    "NPB": "baseball_npb",

    # --- carried by the board, not streamable, and why ---
    # 290 active soccer_* competition keys and NO roll-up ("soccer" is absent;
    # only soccer_other exists). The board's 9,482 SOCCER rows span many of
    # them, so covering it means resolving each row to a competition first --
    # a real piece of work, not a mapping. Biggest single gap by row count.
    "SOCCER": None,
    # No darts key of any kind in the catalogue.
    "DARTS": None,
    # Only basketball_fiba_world_cup_women, which is not what the board's FIBA
    # rows are.
    "FIBA": None,
    # cricket_ipl / cricket_test_match / cricket_t20_asia_cup_women exist but
    # returned 0 upcoming events; no roll-up key.
    "CRICKET": None,
}

# The cap is CONCURRENT connections, 100 on Business, and one socket is opened
# per sport. Well clear of it, but a board that suddenly lists fifty leagues
# should not silently dial fifty sockets against a shared limit.
MAX_STREAMS = 24
# Stop writing below this much free disk. A collector that fills the disk takes
# the machine down with it, and on a 30GB free-tier VM that is a real ceiling
# rather than a theoretical one.
MIN_FREE_MB = 500.0


class Streamer:
    def __init__(self, sports: list[str], log_heartbeats: bool = False):
        self.bus = Bus()
        # flush_every_write: a collector is killed rather than stopped -- VM
        # preemption, a laptop lid, Ctrl-C -- and an unflushed buffer is the
        # data you most wanted, from the minutes just before it died.
        self.log = EventLog(flush_every_write=True)
        self.sports = sports
        self.log_heartbeats = log_heartbeats
        self.started = time.time()
        self.written = 0
        self.dropped_disk = 0
        self.write_error: Exception | None = None
        self.by_venue: dict[str, int] = {}
        self.last_at: dict[str, float] = {}
        self.ws: list[ParlayWS] = []
        self.halted = False

    # ---- consumer ----

    async def _log_consumer(self) -> None:
        sub = self.bus.subscribe_all("eventlog")
        while True:
            env = await sub.get()
            if env.kind == HEARTBEAT and not self.log_heartbeats:
                # Liveness, not market data. Kept out of the log by default so
                # a quiet overnight slate does not write gigabytes of nothing.
                self.last_at[env.venue] = time.time()
                continue
            if self.halted:
                self.dropped_disk += 1
                continue
            try:
                self.log.append(env)
            except Exception as e:  # noqa: BLE001
                # An unguarded append killed THIS TASK, and nothing was
                # watching it: the sockets kept streaming, the status line
                # kept printing, and the process still exited 0 having stopped
                # writing. Halt deliberately instead, so the drop count and
                # the exit status both tell the truth.
                self.write_error = self.write_error or e
                self.halted = True
                self.dropped_disk += 1
                print(f"  !! event-log write failed, halting writes: {e!r}",
                      flush=True)
                continue
            self.written += 1
            self.by_venue[env.venue] = self.by_venue.get(env.venue, 0) + 1
            self.last_at[env.venue] = time.time()

    async def _disk_guard(self, every: float = 60.0) -> None:
        """Stop writing before the disk is full, and say so.

        Checked rather than assumed: this is designed to run unattended for
        months on a small volume, and the failure mode of a full disk is the
        whole machine, not just this process.
        """
        while True:
            await asyncio.sleep(every)
            free_mb = shutil.disk_usage(ROOT).free / 1024 / 1024
            if free_mb < MIN_FREE_MB and not self.halted:
                self.halted = True
                print(f"!! {free_mb:.0f} MB free -- BELOW {MIN_FREE_MB:.0f} MB. "
                      f"Halting writes; the stream stays connected.", flush=True)
                self._notify(f"Stream halted: {free_mb:.0f} MB free",
                             "Writing stopped to protect the disk. Compact or "
                             "prune data/events, then restart.")
            elif free_mb >= MIN_FREE_MB * 1.5 and self.halted:
                self.halted = False
                print(f"disk recovered ({free_mb:.0f} MB); writing again",
                      flush=True)

    def _notify(self, title: str, body: str) -> None:
        try:
            from shared import notify
            notify.push(title, body, tags="floppy_disk", priority="high")
        except Exception:  # noqa: BLE001 -- alerting must never stop collection
            pass

    # ---- status ----

    def status_line(self) -> str:
        up = (time.time() - self.started) / 60.0
        rate = self.written / max(up * 60.0, 1.0)
        live = sum(1 for w in self.ws if getattr(w, "connected", False))
        parts = [f"up {up:.0f}m", f"{live}/{len(self.ws)} connected",
                 f"{self.written:,} events", f"{rate:.1f}/s"]
        free_gb = shutil.disk_usage(ROOT).free / 1024 / 1024 / 1024
        parts.append(f"{free_gb:.1f}GB free")
        if self.halted:
            parts.append("HALTED")
        return "  ".join(parts)

    async def _status(self, every: float) -> None:
        while True:
            await asyncio.sleep(every)
            print(self.status_line(), flush=True)

    # ---- lifecycle ----

    async def run(self, seconds: float | None = None,
                  status_every: float = 300.0) -> None:
        tasks = [asyncio.create_task(self._log_consumer(), name="eventlog"),
                 asyncio.create_task(self._disk_guard(), name="disk"),
                 asyncio.create_task(self._status(status_every), name="status")]
        for s in self.sports:
            w = ParlayWS(s, bus=self.bus)
            self.ws.append(w)
            # ParlayWS.run() already reconnects with capped jittered backoff,
            # so a dropped socket heals without help from here.
            tasks.append(asyncio.create_task(w.run(), name=f"ws-{s}"))

        print(f"streaming {len(self.sports)} sport(s) -> "
              f"{(ROOT / 'data' / 'events')}", flush=True)
        print(f"  {', '.join(self.sports)}", flush=True)
        print("  logging EVERY source including PrizePicks/DFS -- the circular "
              "filter belongs at use, not at capture", flush=True)

        try:
            if seconds:
                await asyncio.sleep(seconds)
            else:
                await asyncio.Future()
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass
        finally:
            for t in tasks:
                t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)
            self.log.close()

    @property
    def stalled(self) -> list[str]:
        """Sports that kept being CLOSED and captured nothing.

        Distinct from a quiet sport, which stays connected and simply has no
        props to send -- boxing_boxing does exactly that. This is the socket
        that reconnects forever and banks zero rows, which `connected` cannot
        show because it samples the moment rather than the history.

        Measured 2026-09-07: MLB, NFL, NCAAF and tennis each cycled on 1013
        "Current snapshot unavailable. Reconnect to reconcile." and published
        zero rows in 90 seconds, while the run printed 11/11 connected and
        exited 0. The old hardcoded default set led with baseball_mlb, so this
        was already true and nothing said so.
        """
        return sorted(w.sport for w in self.ws
                      if w.published == 0 and sum(w.closes.values()) >= 3)

    @property
    def failed(self) -> bool:
        """Did this session fail to do the one thing it exists to do?

        A collector that dropped events, or stopped writing, has failed even
        though every socket stayed up and the status line kept printing. This
        module runs UNATTENDED -- the hand-run one got an exit status first,
        which is backwards: nobody is watching this one's stdout.

        Capturing NOTHING is the same kind of failure and was not covered: a
        run where every sport stalled wrote no history at all and still exited
        0. A run where only some stalled is degraded, not failed -- it says so
        loudly in report() and keeps the events it did get.
        """
        if self.ws and len(self.stalled) == len(self.ws):
            return True
        return bool(self.dropped_disk or self.halted or self.write_error)

    def report(self) -> None:
        mins = (time.time() - self.started) / 60.0
        print("\n" + "=" * 62)
        print(f"streamed {mins:.1f} minutes")
        print(f"  events logged : {self.written:,}")
        if self.dropped_disk:
            print(f"  DROPPED (disk): {self.dropped_disk:,}")
        if self.write_error is not None:
            print(f"  WRITE FAILED  : {self.write_error!r}")
        for v, n in sorted(self.by_venue.items(), key=lambda x: -x[1]):
            print(f"    {v:<14} {n:,}")
        for w in self.ws:
            closes = sum(w.closes.values())
            line = (f"  {w.sport:<24} frames={w.frames:,} rows={w.rows:,} "
                    f"published={w.published:,}")
            if closes:
                codes = ", ".join(f"{k}x{n}" for k, n in sorted(
                    w.closes.items(), key=lambda kv: -kv[1]))
                line += f"  closed {closes}x ({codes})"
            print(line)
        if self.stalled:
            print(f"\n  !! CAPTURED NOTHING: {', '.join(self.stalled)}")
            print("     Reconnected repeatedly and published zero rows. This "
                  "is not a quiet sport --")
            print("     a quiet sport stays connected. Check the close code "
                  "above.")


def board_leagues() -> dict[str, int]:
    """Base leagues on the current board, with row counts.

    Period variants collapse into their base sport: NFL1H, NFLSZN and NFL are
    one connection, not three.
    """
    from shared.leagues import base_league
    counts: dict[str, int] = {}
    path = ROOT / "data" / "board_latest.jsonl"
    if not path.exists():
        return counts
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                lg = base_league(json.loads(line).get("league"))
            except Exception:  # noqa: BLE001 -- one bad line is not the board
                continue
            if lg:
                counts[lg] = counts.get(lg, 0) + 1
    return counts


def sports_for_board(verbose: bool = True) -> list[str]:
    """Every sport key the board has rows for AND the feed has events for.

    Computed, not hardcoded. Both calls it makes -- /sports and
    /sports/{key}/events -- cost 0 credits, so asking is free and the answer
    tracks the season instead of going stale in a tuple.

    A key with no upcoming events is dropped rather than dialled: the socket
    would connect and carry nothing, and it would still hold a slot against
    the concurrent cap. That is how LoL and Valorant fall out today -- both are
    on the board, both are real keys, and both had 0 events at 2026-09-07.
    """
    from shared.feeds.parlayapi import ParlayClient

    counts = board_leagues()
    if not counts:
        if verbose:
            print("no board to read; falling back to the default sport set",
                  flush=True)
        return list(DEFAULT_SPORTS)

    c = ParlayClient()
    data, _ = c._get("/sports")
    rows = data if isinstance(data, list) else (data.get("data") or [])
    active = {r.get("key") for r in rows if r.get("active")}

    chosen: list[str] = []
    skipped: list[str] = []
    for lg, n in sorted(counts.items(), key=lambda x: -x[1]):
        key = STREAM_SPORT_KEY.get(lg)
        if key is None:
            skipped.append(f"{lg} ({n:,} rows): not carried by the feed"
                           if lg in STREAM_SPORT_KEY else
                           f"{lg} ({n:,} rows): unmapped")
            continue
        if key not in active:
            skipped.append(f"{lg} ({n:,} rows): {key} not active")
            continue
        try:
            events = len(c.list_events(key))
        except Exception as e:  # noqa: BLE001 -- a probe must not stop the run
            skipped.append(f"{lg} ({n:,} rows): {key} probe failed: {e}")
            continue
        if not events:
            skipped.append(f"{lg} ({n:,} rows): {key} has no upcoming events")
            continue
        chosen.append(key)

    if len(chosen) > MAX_STREAMS:
        skipped.append(f"capped at {MAX_STREAMS} of {len(chosen)} streams")
        chosen = chosen[:MAX_STREAMS]

    if verbose:
        print(f"board has {len(counts)} base league(s); "
              f"streaming {len(chosen)}", flush=True)
        for s in skipped:
            print(f"  skip {s}", flush=True)
    return chosen


def list_in_season() -> None:
    """Sports with events in the last 24h, so a stream has something to carry."""
    from shared.feeds.parlayapi import ParlayClient
    c = ParlayClient()
    data, _ = c._get("/sports")
    rows = data if isinstance(data, list) else (data.get("data") or [])
    active = [r for r in rows if r.get("active")]
    # Mark what `--sports auto` would ACTUALLY open today, not a static tuple.
    # The old marker pointed at DEFAULT_SPORTS, which is now only the fallback,
    # so the listing would have advertised a set the collector no longer uses.
    chosen = set(sports_for_board(verbose=False))
    print(f"{len(active)} active of {len(rows)} sports")
    for r in sorted(active, key=lambda r: (r.get("group") or "", r.get("key"))):
        mark = " *" if r.get("key") in chosen else "  "
        print(f" {mark} {r.get('key'):<38} {r.get('title')}")
    print(f"\n * = {len(chosen)} stream(s) `--sports auto` opens right now")


def main() -> int:
    ap = argparse.ArgumentParser(description="headless ParlayAPI event logger")
    ap.add_argument("--sports", default="auto",
                    help="comma-separated sport keys, or 'auto' (default) to "
                         "stream every league on the board that the feed has "
                         "upcoming events for")
    ap.add_argument("--hours", type=float, default=None,
                    help="stop after N hours (default: run until killed)")
    ap.add_argument("--status-every", type=float, default=300.0)
    ap.add_argument("--heartbeats", action="store_true",
                    help="log heartbeat frames too; off by default because a "
                         "quiet slate would write gigabytes of liveness")
    ap.add_argument("--list", action="store_true",
                    help="show which sports are in season and exit")
    args = ap.parse_args()

    if args.list:
        list_in_season()
        return 0

    if args.sports.strip().lower() == "auto":
        sports = sports_for_board()
    else:
        sports = [s.strip() for s in args.sports.split(",") if s.strip()]
    if not sports:
        raise SystemExit("no sports given")

    s = Streamer(sports, log_heartbeats=args.heartbeats)
    try:
        asyncio.run(s.run(seconds=args.hours * 3600 if args.hours else None,
                          status_every=args.status_every))
    except (KeyboardInterrupt, asyncio.CancelledError):
        # Ctrl+C is the ordinary way to end an unbounded session, and on 3.11+
        # asyncio.Runner delivers it as a CANCELLATION of the main task rather
        # than as KeyboardInterrupt. Catching only the latter is how the same
        # exit status went missing in prediction/parlay_ws.py.
        pass
    finally:
        s.report()
    # The status is read from the Streamer, not returned through the coroutine,
    # so it survives every way the run can end.
    return 1 if s.failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
