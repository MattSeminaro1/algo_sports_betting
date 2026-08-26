"""Live side-by-side of ONE game across Kalshi and DKeX.

Both venues quote the same binary outcome, so their prices are directly
comparable with no devigging or modelling in between -- the cleanest possible
test of whether the two disagree, and by how much.

An in-play game is the useful case. Pre-game lines barely move, so two venues
tracking the same consensus look identical whatever their internals. Prices
move constantly during a game, and a venue that lags shows it.

    python -m run.compare_game --team DET --minutes 10

Kalshi arrives over its own WebSocket. DKeX arrives only while a browser tab is
open on that game with the extension loaded -- so the readout says plainly when
that side is missing rather than implying agreement from absence.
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
from shared.envelope import BOOK_DELTA, BOOK_SNAPSHOT, QUOTE
from shared.eventlog import EventLog


class GameCompare:
    def __init__(self, tickers: list[str], teams: list[str], port: int = 8787):
        self.bus = Bus()
        self.log = EventLog()
        self.books = BookStore()
        self.dkex = DkexMarkets()
        self.tickers = tickers
        self.teams = [t.lower() for t in teams]
        self.port = port
        self.kalshi: KalshiWS | None = None
        self.bridge: DkexBridge | None = None
        self.samples: list[tuple] = []
        self.dkex_source_ts = 0.0
        self.dkex_buffered = 0
        self.skipped_stale = 0

    # Beyond this the DKeX quote is not a current price and must not be
    # differenced against a live Kalshi mid.
    STALE_AFTER = 20.0

    async def _log_consumer(self) -> None:
        sub = self.bus.subscribe_all("eventlog")
        while True:
            self.log.append(await sub.get())

    async def _kalshi(self) -> None:
        sub = self.bus.subscribe_ordered("kbook")
        while True:
            env = await sub.get()
            if env.venue != "kalshi":
                continue
            if not self.books.seq.check(env.seq):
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
        sub = self.bus.subscribe_latest("dkex")
        while True:
            for env in await sub.drain():
                if env.venue == "dkex" and env.kind == QUOTE:
                    self.dkex.apply(env)
                    # Track the VENUE's clock, not ours. A reconnect flush
                    # arrives with ingest "now" while carrying minutes-old
                    # prices -- exactly what manufactured a phantom 7c gap on
                    # 2026-08-26 before this guard existed.
                    self.dkex_source_ts = max(getattr(self, "dkex_source_ts", 0.0),
                                              env.source_ts)
                    if env.buffered:
                        self.dkex_buffered += 1

    # ---- readout ----

    def _dkex_moneyline(self):
        """(label -> devigged prob, staleness) for this game's moneyline.

        Devigged so it is comparable to a Kalshi mid: DKeX quotes each side as
        a whole percent summing to ~101, and that extra cent is spread, not
        opinion.
        """
        for mid, sels, over in self.dkex.two_sided():
            if any(s.get("points") is not None for s in sels):
                continue                      # run line
            labels = " ".join((s.get("label") or "").lower() for s in sels)
            if not any(t in labels for t in self.teams):
                continue
            tot = sum(s["implied"] for s in sels)
            return ({s["label"]: s["implied"] / tot for s in sels}, over)
        return None, None

    def line(self) -> str:
        now = datetime.datetime.now().strftime("%H:%M:%S")
        parts = [f"[{now}]"]

        kal = {}
        for b in self.books.tradeable():
            team = b.market_id.rsplit("-", 1)[-1]
            if b.mid is not None:
                kal[team] = b.mid / 100.0
        if kal:
            parts.append(" | ".join(
                f"K {t} {p * 100:5.2f}%" for t, p in sorted(kal.items())))
        else:
            parts.append("K --no book--")

        dk, over = self._dkex_moneyline()
        dk_stale = (time.time() - self.dkex_source_ts) if self.dkex_source_ts else None
        if dk:
            parts.append(" | ".join(
                f"D {lbl.split()[-1][:3]} {p * 100:5.2f}%"
                for lbl, p in sorted(dk.items())))
            if dk_stale is not None and dk_stale > self.STALE_AFTER:
                # Show the price but refuse to difference it. Reporting a gap
                # against a stale quote invents an edge that is not there.
                self.skipped_stale += 1
                parts.append(f"** DKeX quote {dk_stale:.0f}s old -- gap suppressed **")
                return "  ".join(parts)
            # Match on the trailing team token so KXMLB...-DET lines up with
            # "DET Tigers" without hardcoding either venue's naming.
            gaps = []
            for lbl, dp in dk.items():
                for t, kp in kal.items():
                    if t.lower() in lbl.lower() or lbl.split()[0].lower() == t.lower():
                        gaps.append((lbl.split()[-1][:3], (dp - kp) * 100))
            if gaps:
                parts.append(" | ".join(f"gap {t} {g:+5.2f}c" for t, g in gaps))
                self.samples.append((time.time(), dict(gaps)))
        else:
            parts.append("D --no quote (open the game on DKeX)--")
        return "  ".join(parts)

    async def _ticker(self, every: float) -> None:
        while True:
            await asyncio.sleep(every)
            print(self.line(), flush=True)

    async def run(self, seconds: float, every: float = 10.0) -> None:
        self.kalshi = KalshiWS(self.bus, self.tickers)
        self.bridge = DkexBridge(bus=self.bus, capture=True)
        tasks = [asyncio.create_task(t) for t in (
            self._log_consumer(), self._kalshi(), self._dkex_state(),
            self.kalshi.run(), serve(self.bridge, port=self.port),
            self._ticker(every))]
        try:
            await asyncio.sleep(seconds)
        finally:
            for t in tasks:
                t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)
            self.log.close()
            self.bridge.close()

    def report(self) -> None:
        print("\n" + "=" * 68)
        print(f"kalshi frames {self.kalshi.messages if self.kalshi else 0}, "
              f"gaps {self.books.seq.gaps_seen}, "
              f"dkex frames {self.bridge.frames if self.bridge else 0} "
              f"({self.bridge.price_frames if self.bridge else 0} from price hosts)")
        for b in sorted(self.books.tradeable(), key=lambda x: x.market_id):
            print(f"  {b}")
        if not self.samples:
            n_sel = len(self.dkex.selections)
            typed = sum(1 for p in self.dkex.selections.values()
                        if p.get("outcome_type"))
            print(f"\nNo paired samples. DKeX selections held: {n_sel}, "
                  f"of which {typed} carry outcome_type.")
            if n_sel and not typed:
                # The case that cost two runs to diagnose: frames flowing, but
                # every one a partial delta, so no market can ever be paired.
                print("  Every selection arrived as a PARTIAL delta -- price"
                      " updates omit outcomeType/marketId.")
                print("  RELOAD the DKeX tab (F5) while this is running: page"
                      " load fires the REST")
                print("  snapshot that carries the full records, and the merge"
                      " fills in from there.")
            elif not n_sel:
                print("  No DKeX price data at all -- check the extension is"
                      " loaded and the tab is in the FOREGROUND.")
            else:
                print("  Typed selections exist but none matched "
                      f"{self.teams} as a two-way market.")
            return
        per_team: dict[str, list[float]] = {}
        for _, gaps in self.samples:
            for t, g in gaps.items():
                per_team.setdefault(t, []).append(g)
        if self.dkex_buffered or self.skipped_stale:
            print(f"\n  {self.dkex_buffered} DKeX updates arrived buffered; "
                  f"{self.skipped_stale} samples suppressed as stale.")
        print(f"\nDKeX minus Kalshi, over {len(self.samples)} samples:")
        for t, gs in per_team.items():
            gs_sorted = sorted(gs)
            print(f"  {t}: median {gs_sorted[len(gs_sorted) // 2]:+.2f}c   "
                  f"min {gs_sorted[0]:+.2f}c   max {gs_sorted[-1]:+.2f}c")


def _main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--team", nargs="*", default=["DET", "TB"],
                    help="team tokens to match in market names")
    ap.add_argument("--minutes", type=float, default=5.0)
    ap.add_argument("--every", type=float, default=10.0)
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args()

    from prediction.kalshi import SERIES, fetch_series_markets
    toks = [t.upper() for t in args.team]
    tickers = [m.ticker for m in fetch_series_markets(SERIES["mlb_game"])
               if all(t in m.ticker.upper() for t in toks)]
    if not tickers:
        print(f"no Kalshi market matching all of {toks}")
        return
    print(f"kalshi markets: {tickers}")
    print("open the same game on DKeX (extension loaded) for the other side\n")

    c = GameCompare(tickers, args.team, args.port)
    try:
        asyncio.run(c.run(args.minutes * 60, args.every))
    except KeyboardInterrupt:
        pass
    finally:
        c.report()


if __name__ == "__main__":
    _main()
