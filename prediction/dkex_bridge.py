"""Local WebSocket server that the browser extension pushes DKeX traffic into.

DKeX has no public API, so the only way to see its prices is to observe what
its own web app already receives in your browser. The extension hooks the
page's WebSocket and fetch/XHR, and forwards every frame here; this process
turns them into Envelopes on the same bus Kalshi feeds.

The direction of the connection matters: the EXTENSION dials US. A browser
cannot accept inbound connections, and MV3 service workers are killed when
idle, so the page-side must initiate and reconnect.

READ-ONLY BY CONSTRUCTION
-------------------------
This receives frames and never sends commands back to the page. There is no
code path from here that can place, modify, or cancel an order -- the extension
observes and displays, and every order is placed by hand in the normal UI.

CAPTURE MODE FIRST
------------------
We do not yet know DKeX's message shape, or even whether prices arrive over
WebSocket rather than polled REST. So the default mode interprets nothing: it
writes every frame verbatim to a discovery file and reports what it saw. That
is the same approach that caught three wrong assumptions in the Kalshi feed
before any parser trusted them. Once the shape is known, `_to_envelope` grows a
real parser and the frames start flowing onto the bus.

Binds to 127.0.0.1 only. Any local process could still connect, which is
acceptable for a read-only dev tool on your own machine, but is the reason it
must never gain a write path.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import time
from pathlib import Path

from prediction.dkex_parse import (PRICE_REST_HOST, PRICE_WS_HOST, DkexMarkets,
                                   parse_frame)
from shared.bus import Bus

HOST = "127.0.0.1"
PORT = 8787
VENUE = "dkex"

ROOT = Path(__file__).resolve().parent.parent
DISCOVERY_DIR = ROOT / "data" / "dkex_capture"


class DkexBridge:
    """Accepts the extension's connection and handles captured frames."""

    def __init__(self, bus: Bus | None = None, capture: bool = True,
                 discovery_dir: Path | None = None):
        self.bus = bus
        self.capture = capture
        self.discovery_dir = discovery_dir or DISCOVERY_DIR
        self.frames = 0
        self.published = 0
        self.clients = 0
        self.parse_errors = 0
        self.state = DkexMarkets()
        # Counted separately so "extension isn't running" and "extension is
        # running but the page isn't streaming prices" are distinguishable.
        # Both look like zero prices, and they need opposite fixes.
        self.price_frames = 0
        # Discovery bookkeeping: what kinds of traffic, from which endpoints.
        self.by_kind: collections.Counter = collections.Counter()
        self.by_url: collections.Counter = collections.Counter()
        self._fh = None

    def _discovery_handle(self):
        if self._fh is None:
            self.discovery_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            path = self.discovery_dir / f"capture_{stamp}.jsonl"
            self._fh = path.open("a", encoding="utf-8")
            print(f"  capturing raw frames -> {path}")
        return self._fh

    def _to_envelopes(self, frame: dict) -> list:
        """Captured frame -> Envelopes (possibly none).

        Most captured traffic is not market data -- geocomply pings, Datadog
        RUM, sportradar widgets -- so returning [] is the common case.
        """
        try:
            return parse_frame(frame)
        except Exception as e:
            # A parser bug must not take down capture; the raw frame is still
            # written to the discovery file and can be reprocessed later.
            self.parse_errors += 1
            if self.parse_errors <= 3:
                print(f"  parse error ({type(e).__name__}: {str(e)[:100]})")
            return []

    async def _handle(self, ws) -> None:
        self.clients += 1
        peer = getattr(ws, "remote_address", ("?",))[0]
        print(f"  extension connected ({peer}); clients={self.clients}")
        try:
            async for raw in ws:
                self.frames += 1
                try:
                    frame = json.loads(raw)
                except json.JSONDecodeError:
                    frame = {"kind": "unparseable", "data": str(raw)[:2000]}

                self.by_kind[frame.get("kind", "?")] += 1
                url = frame.get("url") or ""
                if PRICE_WS_HOST in url or PRICE_REST_HOST in url:
                    self.price_frames += 1
                if url:
                    # Group by path, not full URL -- query strings explode the
                    # counts and hide the handful of endpoints that matter.
                    self.by_url[url.split("?")[0][:110]] += 1

                if self.capture:
                    self._discovery_handle().write(
                        json.dumps(frame, separators=(",", ":")) + "\n")
                    self._fh.flush()

                for env in self._to_envelopes(frame):
                    if self.bus is not None:
                        self.bus.publish(env)
                    self.state.apply(env)
                    self.published += 1
        except Exception as e:
            print(f"  extension connection error: {type(e).__name__}: {str(e)[:120]}")
        finally:
            self.clients -= 1
            print(f"  extension disconnected; {self.frames} frames so far")

    def report(self) -> None:
        print(f"\n--- capture summary: {self.frames} frames ---")
        if not self.frames:
            print("  NOTHING CAPTURED. Either the extension isn't loaded, the")
            print("  page wasn't open, or DKeX delivers prices some other way.")
            return
        print("  by kind:")
        for k, n in self.by_kind.most_common():
            print(f"    {k:<20} {n}")
        print("  busiest endpoints:")
        for u, n in self.by_url.most_common(12):
            print(f"    {n:>6}  {u}")

        print(f"\n  frames from price hosts: {self.price_frames} of {self.frames}")
        print(f"  price updates parsed: {self.published}"
              + (f"  ({self.parse_errors} parse errors)" if self.parse_errors else ""))
        if self.frames and not self.price_frames:
            print("  >> Extension IS connected but the page never touched the")
            print("     price feed. Open a game/markets view on DKeX and keep")
            print("     that tab in the FOREGROUND -- Chrome throttles background")
            print("     tabs and the app drops its price socket when idle.")
        elif self.price_frames and not self.published:
            print("  >> Price-host traffic arrived but nothing parsed -- the wire")
            print("     format has probably changed. Inspect the capture file.")
        two = self.state.two_sided()
        if two:
            sp = sorted(o * 100 for _, _, o in two)
            print(f"  two-way markets: {len(two)}   spread median "
                  f"{sp[len(sp) // 2]:.1f}c  (min {sp[0]:.1f}c, max {sp[-1]:.1f}c)")
            print("  tightest:")
            for mid, sels, over in two[:6]:
                sides = "  vs  ".join(
                    f"{s['label']} {s['american']} ({s['implied'] * 100:.1f}%)"
                    for s in sels)
                print(f"    {over * 100:5.1f}c  {sides}")

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None


async def serve(bridge: DkexBridge, host: str = HOST, port: int = PORT,
                seconds: float | None = None) -> None:
    import websockets

    async with websockets.serve(bridge._handle, host, port,
                                max_size=8 * 1024 * 1024):
        print(f"dkex bridge listening on ws://{host}:{port}")
        print("load the extension, then open https://predictions.draftkings.com/en/")
        if seconds:
            print(f"capturing for {seconds:.0f}s...")
            await asyncio.sleep(seconds)
        else:
            print("Ctrl-C to stop.")
            await asyncio.Future()


def _main() -> None:
    ap = argparse.ArgumentParser(description="DKeX capture bridge")
    ap.add_argument("--seconds", type=float, default=None,
                    help="stop after N seconds (default: run until Ctrl-C)")
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()

    bridge = DkexBridge(bus=Bus(), capture=True)
    try:
        asyncio.run(serve(bridge, port=args.port, seconds=args.seconds))
    except KeyboardInterrupt:
        pass
    finally:
        bridge.report()
        bridge.close()


if __name__ == "__main__":
    _main()
