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

from shared.bus import Bus
from shared.envelope import QUOTE, make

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

    def _to_envelope(self, frame: dict):
        """Captured frame -> Envelope, or None.

        Intentionally minimal until the wire format is known. Returning None
        for everything in capture mode is correct: publishing frames we cannot
        interpret would put junk in the event log under a market_key we made up.
        """
        if not self.capture:
            # Placeholder for the real parser, written once discovery tells us
            # the field names. Kept explicit so the gap is obvious.
            return None
        return None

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
                if url:
                    # Group by path, not full URL -- query strings explode the
                    # counts and hide the handful of endpoints that matter.
                    self.by_url[url.split("?")[0][:110]] += 1

                if self.capture:
                    self._discovery_handle().write(
                        json.dumps(frame, separators=(",", ":")) + "\n")
                    self._fh.flush()

                env = self._to_envelope(frame)
                if env is not None and self.bus is not None:
                    self.bus.publish(env)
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
