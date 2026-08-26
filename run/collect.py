"""Run every producer into one event log.

This is the measurement rig. It answers the question the whole project has been
circling: how often does DraftKings disagree with the wider market, by how much,
and for how long does the gap survive?

    Kalshi WS  ─┐
                ├──► bus ──┬──► event log      (append-only, replayable)
    DKeX bridge ┘          ├──► Kalshi books   (snapshot + sequenced deltas)
    (extension)            └──► DKeX prices    (latest quote per selection)

Each consumer gets the backpressure policy its correctness demands: the log
never drops, the Kalshi book never loses ORDER (a gap corrupts rather than
delays), and DKeX prices are conflated because a newer quote supersedes an
older one.

The DKeX half only produces data while a browser tab is open with the extension
loaded, so it is treated as best-effort: the collector runs and reports whether
that side is alive rather than requiring it.

Run it across a slate:
    python -m run.collect                       # until Ctrl-C
    python -m run.collect --hours 4
    python -m run.collect --no-kalshi           # DKeX only
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import time

from prediction.book import BookStore
from prediction.dkex_bridge import DkexBridge, serve
from prediction.dkex_parse import DkexMarkets
from prediction.kalshi_ws import KalshiWS
from shared.bus import Bus
from shared.envelope import BOOK_DELTA, BOOK_SNAPSHOT
from shared.eventlog import EventLog


class Collector:
    def __init__(self, use_kalshi: bool = True, use_dkex: bool = True,
                 tickers: list[str] | None = None, port: int = 8787):
        self.bus = Bus()
        self.log = EventLog()
        self.books = BookStore()
        self.dkex = DkexMarkets()
        self.use_kalshi, self.use_dkex = use_kalshi, use_dkex
        self.tickers = tickers or []
        self.port = port
        self.kalshi: KalshiWS | None = None
        self.bridge: DkexBridge | None = None
        self.started = time.time()
        self.last_dkex_ts = 0.0
        self.last_kalshi_ts = 0.0
        # Tracked separately from arrival time: a buffered flush after a
        # reconnect arrives "now" while carrying prices a minute old.
        self.buffered_seen = {"kalshi": 0, "dkex": 0}
        self.worst_staleness = {"kalshi": 0.0, "dkex": 0.0}

    def _note_timing(self, env) -> None:
        if env.buffered:
            self.buffered_seen[env.venue] = self.buffered_seen.get(env.venue, 0) + 1
        s = env.staleness()
        if s > self.worst_staleness.get(env.venue, 0.0):
            self.worst_staleness[env.venue] = s

    # ---- consumers ----

    async def _log_consumer(self) -> None:
        sub = self.bus.subscribe_all("eventlog")
        while True:
            self.log.append(await sub.get())

    async def _kalshi_books(self) -> None:
        sub = self.bus.subscribe_ordered("kalshi_book")
        while True:
            env = await sub.get()
            if env.venue != "kalshi":
                continue
            self.last_kalshi_ts = time.time()
            self._note_timing(env)

            # If the bus itself had to drop messages, the book is as suspect as
            # if the venue had skipped a sequence number -- same repair.
            if sub.overflowed:
                self.books.mark_all_stale()
                sub.acknowledge_resync()

            gap = self.books.seq.check(env.seq)
            if not gap:
                # One counter serves every market on the subscription, so a gap
                # does not say WHICH markets were affected. All must resync.
                self.books.mark_all_stale()
                if self.kalshi:
                    for m in self.books.unhealthy():
                        self.kalshi.request_resync(m)

            b = self.books.get(env.venue_id)
            if env.kind == BOOK_SNAPSHOT:
                b.apply_snapshot(env.payload["yes"], env.payload["no"], ts=env.source_ts)
            elif env.kind == BOOK_DELTA:
                b.apply_delta(env.payload["side"], env.payload["price"],
                              env.payload["delta"], ts=env.source_ts)

    async def _dkex_state(self) -> None:
        # Conflated: only the newest quote per selection matters for state.
        sub = self.bus.subscribe_latest("dkex_state")
        while True:
            for env in await sub.drain():
                if env.venue == "dkex":
                    self.dkex.apply(env)
                    self.last_dkex_ts = time.time()
                    self._note_timing(env)

    # ---- reporting ----

    def status_line(self) -> str:
        now = time.time()
        up = now - self.started
        k_books = len(self.books.tradeable())
        k_age = (now - self.last_kalshi_ts) if self.last_kalshi_ts else None
        d_age = (now - self.last_dkex_ts) if self.last_dkex_ts else None

        def fresh(age, venue):
            # Two different failures, two different checks. Silence means a
            # dead feed, which looks identical to a quiet market. BUFFERED
            # means data arrived on time but was already old when it did --
            # the reconnect-flush case, which an arrival-time check waves
            # straight through.
            if age is None:
                return "no data"
            s = f"{age:.0f}s ago"
            if age > 120:
                s += " STALE"
            if self.buffered_seen.get(venue):
                s += f" BUFFERED x{self.buffered_seen[venue]}"
            return s

        two = self.dkex.two_sided()
        sp = sorted(o * 100 for _, _, o in two)
        med = f"{sp[len(sp) // 2]:.1f}c" if sp else "-"
        return (f"[{datetime.datetime.now():%H:%M:%S}] up {up / 60:.0f}m | "
                f"logged {self.log.written} | "
                f"kalshi {k_books} books ({fresh(k_age, 'kalshi')}) | "
                f"dkex {len(self.dkex.selections)} sel, {len(two)} 2-way "
                f"median {med} ({fresh(d_age, 'dkex')})")

    async def _status(self, every: float) -> None:
        while True:
            await asyncio.sleep(every)
            print(self.status_line(), flush=True)

    # ---- lifecycle ----

    async def run(self, seconds: float | None = None, status_every: float = 60.0) -> None:
        tasks = [asyncio.create_task(self._log_consumer(), name="eventlog")]

        if self.use_kalshi:
            if not self.tickers:
                from prediction.kalshi import SERIES, fetch_series_markets
                ms = fetch_series_markets(SERIES["mlb_game"])
                # Cap the subscription: every market shares one sequence
                # counter, so a wider subscription means more traffic and more
                # chances for a gap to invalidate everything at once.
                self.tickers = [m.ticker for m in ms[:40]]
                print(f"kalshi: {len(ms)} open MLB markets, subscribing to "
                      f"{len(self.tickers)}")
            self.kalshi = KalshiWS(self.bus, self.tickers)
            tasks += [asyncio.create_task(self.kalshi.run(), name="kalshi_ws"),
                      asyncio.create_task(self._kalshi_books(), name="kalshi_books")]

        if self.use_dkex:
            self.bridge = DkexBridge(bus=self.bus, capture=True)
            tasks += [asyncio.create_task(serve(self.bridge, port=self.port),
                                          name="dkex_bridge"),
                      asyncio.create_task(self._dkex_state(), name="dkex_state")]

        tasks.append(asyncio.create_task(self._status(status_every), name="status"))
        print(self.status_line(), flush=True)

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
            # Let cancellation settle so the log's final writes land before
            # the handles close.
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)
            self.log.close()
            if self.bridge:
                self.bridge.close()

    def report(self) -> None:
        print("\n" + "=" * 70)
        print(f"collected for {(time.time() - self.started) / 60:.1f} minutes")
        print(f"  events logged      : {self.log.written}")
        if self.kalshi:
            print(f"  kalshi frames      : {self.kalshi.messages}")
            print(f"  kalshi seq gaps    : {self.books.seq.gaps_seen}")
            healthy = self.books.tradeable()
            print(f"  kalshi books       : {len(healthy)} tradeable "
                  f"of {len(self.books.books)}")
            sp = sorted(b.spread for b in healthy if b.spread is not None)
            if sp:
                print(f"  kalshi spread      : median {sp[len(sp) // 2]}c "
                      f"(min {sp[0]}c, max {sp[-1]}c)")
        if self.bridge:
            print(f"  dkex frames        : {self.bridge.frames}")
            print(f"  dkex price updates : {self.bridge.published}")
            two = self.dkex.two_sided()
            sp = sorted(o * 100 for _, _, o in two)
            if sp:
                print(f"  dkex two-way       : {len(two)} markets")
                print(f"  dkex spread        : median {sp[len(sp) // 2]:.1f}c "
                      f"(min {sp[0]:.1f}c, max {sp[-1]:.1f}c)")
            else:
                print(f"  dkex price frames  : {self.bridge.price_frames}")
                if self.bridge.frames == 0:
                    print("  dkex               : NO FRAMES -- extension not "
                          "loaded, or no DK tab open")
                elif self.bridge.price_frames == 0:
                    print("  dkex               : connected, but the page never "
                          "touched the price feed.")
                    print("                       Open a markets view and keep "
                          "that tab in the FOREGROUND.")
        print("\n  feed timing (source -> ingest):")
        for venue in ("kalshi", "dkex"):
            n = self.buffered_seen.get(venue, 0)
            worst = self.worst_staleness.get(venue, 0.0)
            if worst:
                note = f"  <-- {n} arrived buffered" if n else ""
                print(f"    {venue:<8} worst staleness {worst:6.1f}s{note}")
        if any(self.buffered_seen.values()):
            print("    Buffered data arrives on time but is already old. Never")
            print("    price off it -- check staleness(), not just age().")

        print(f"\nreplay with: shared.eventlog.replay()")


def _main() -> None:
    ap = argparse.ArgumentParser(description="Collect all feeds into the event log")
    ap.add_argument("--hours", type=float, default=None)
    ap.add_argument("--minutes", type=float, default=None)
    ap.add_argument("--no-kalshi", action="store_true")
    ap.add_argument("--no-dkex", action="store_true")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--status-every", type=float, default=60.0)
    ap.add_argument("--tickers", nargs="*", default=None)
    args = ap.parse_args()

    seconds = None
    if args.hours:
        seconds = args.hours * 3600
    elif args.minutes:
        seconds = args.minutes * 60

    c = Collector(use_kalshi=not args.no_kalshi, use_dkex=not args.no_dkex,
                  tickers=args.tickers, port=args.port)
    try:
        asyncio.run(c.run(seconds=seconds, status_every=args.status_every))
    except KeyboardInterrupt:
        pass
    finally:
        c.report()


if __name__ == "__main__":
    _main()
