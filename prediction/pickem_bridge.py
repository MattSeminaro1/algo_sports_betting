"""Local server the PrizePicks extension pushes into.

Three jobs, in order of how much they matter:

  1. CAPTURE what you actually place. The bet log has 10 settled entries and
     one with P&L recorded, against roughly 400 needed to detect a 20% edge.
     Manual logging is the binding constraint on ever knowing whether this
     works, and automatic capture removes it.
  2. Read the slip being built, so the overlay can price it before submission.
  3. Feed settlement later, so entries close themselves.

Same shape as dkex_bridge: the extension dials in, frames arrive as JSON, raw
frames are written verbatim before anything interprets them.

READ-ONLY TOWARD THE PAGE. Nothing here sends commands back. It observes the
slip you built and the entries you placed; it cannot build or submit either.

WHY RAW-FIRST, AGAIN
--------------------
Every parser written today against a guessed schema was wrong -- Kalshi's
sequence numbers were per-subscription not per-market, DKeX's deltas omitted
the fields the docs promised, and eight separate "signals" turned out to be
methodology artifacts. Capture first, interpret second, and keep the raw frames
so a parser fix is a re-read rather than a lost week of data.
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
PORT = 8788                     # 8787 belongs to the DKeX bridge
VENUE = "prizepicks"

ROOT = Path(__file__).resolve().parent.parent
CAPTURE_DIR = ROOT / "data" / "pickem_capture"
SLIP_DIR = ROOT / "data" / "pickem_slips"

# PrizePicks' own API hosts. Everything else the page talks to -- analytics,
# session, CDN -- is noise for our purposes.
API_HOSTS = ("api.prizepicks.com", "api.prizepicks.net", "prizepicks.com/api")


class PickemBridge:
    def __init__(self, bus: Bus | None = None, capture: bool = True):
        self.bus = bus
        self.capture = capture
        self.frames = 0
        self.api_frames = 0
        self.published = 0
        self.clients = 0
        self.heartbeats = 0
        self.slips = 0
        self._slip_fh = None
        self.by_kind: collections.Counter = collections.Counter()
        self.by_url: collections.Counter = collections.Counter()
        # Endpoints that look like they carry an entry/slip, surfaced so the
        # first capture session tells us where to point the parser.
        self.interesting: collections.Counter = collections.Counter()
        self._fh = None

    def _handle_file(self):
        if self._fh is None:
            CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
            path = CAPTURE_DIR / f"capture_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
            self._fh = path.open("a", encoding="utf-8")
            print(f"  capturing raw frames -> {path}")
        return self._fh

    def _write_slip(self, frame: dict) -> None:
        """Append a slip snapshot, and keep the newest one at a fixed path.

        The fixed path is what price_slip reads: "the slip on screen right now"
        needs no timestamp hunting, and a slip is superseded the moment it is
        edited.
        """
        SLIP_DIR.mkdir(parents=True, exist_ok=True)
        if self._slip_fh is None:
            path = SLIP_DIR / f"slips_{time.strftime('%Y%m%d')}.jsonl"
            self._slip_fh = path.open("a", encoding="utf-8")
        self._slip_fh.write(json.dumps(frame, separators=(",", ":")) + "\n")
        self._slip_fh.flush()
        (SLIP_DIR / "slip_latest.json").write_text(
            json.dumps(frame, indent=2), encoding="utf-8")

    def _classify(self, url: str, body: str) -> None:
        """Note endpoints whose payload smells like a slip or a placed entry.

        Deliberately keyword-based rather than schema-based: we do not know the
        schema yet, and that is the point of the session.
        """
        low = (body or "")[:4000].lower()
        for kw in ("entry", "wager", "slip", "lineup", "projection",
                   "payout", "multiplier", "settle"):
            if kw in low:
                self.interesting[f"{url.split('?')[0][:70]} :: {kw}"] += 1

    async def _serve(self, ws) -> None:
        self.clients += 1
        print(f"  extension connected; clients={self.clients}")
        try:
            async for raw in ws:
                self.frames += 1
                try:
                    frame = json.loads(raw)
                except json.JSONDecodeError:
                    frame = {"kind": "unparseable", "data": str(raw)[:2000]}

                kind = frame.get("kind", "?")
                self.by_kind[kind] += 1
                if kind == "dom_slip":
                    # The slip being built, read off the rendered page because
                    # it never crosses the network. Kept in its own file: it is
                    # a handful of frames among tens of thousands of streamed
                    # quotes, and it is the only one worth reading live.
                    self.slips += 1
                    self._write_slip(frame)
                    m = frame.get("multiplier")
                    print(f"  SLIP: {frame.get('n_side_tokens')} legs"
                          f"{f', {m}x displayed' if m else ''}")
                if kind == "hook_installed":
                    # Heartbeat, not page traffic. Counted separately so the
                    # report can tell "hook is alive but the page is quiet"
                    # apart from "nothing is capturing at all" -- those need
                    # completely different fixes and look identical otherwise.
                    self.heartbeats += 1
                    if self.heartbeats == 1:
                        print(f"  hook alive in the page: {frame.get('url', '')[:80]}"
                              f"  wsHooked={frame.get('wsHooked')}")
                url = str(frame.get("url") or "")
                if url:
                    self.by_url[url.split("?")[0][:80]] += 1
                if any(h in url for h in API_HOSTS):
                    self.api_frames += 1
                    self._classify(url, frame.get("data") or "")

                if self.capture:
                    self._handle_file().write(
                        json.dumps(frame, separators=(",", ":")) + "\n")
                    self._fh.flush()

                if self.bus is not None and any(h in url for h in API_HOSTS):
                    self.bus.publish(make(VENUE, QUOTE, url.split("?")[0][:120],
                                          {"kind": frame.get("kind"),
                                           "bytes": len(frame.get("data") or "")}))
                    self.published += 1
        except Exception as e:
            print(f"  connection error: {type(e).__name__}: {str(e)[:100]}")
        finally:
            self.clients -= 1
            print(f"  extension disconnected; {self.frames} frames")

    def report(self) -> None:
        traffic = self.frames - self.heartbeats
        print(f"\n--- {self.frames} frames ({traffic} page traffic, "
              f"{self.heartbeats} heartbeat), {self.api_frames} from PP APIs ---")
        if not self.frames:
            print("  NOTHING CAPTURED, and no heartbeat either. The hook is not")
            print("  running in the page. Usual cause: the tab was open before")
            print("  the extension was loaded -- content scripts do not inject")
            print("  into existing tabs. Reload the PrizePicks tab.")
            return
        if self.slips:
            print(f"  {self.slips} slip snapshot(s) read off the page -> "
                  f"{SLIP_DIR / 'slip_latest.json'}")
        if self.heartbeats and not traffic:
            print("  Hook IS alive (heartbeats arriving) but the page sent no")
            print("  fetch/XHR/WebSocket traffic. The board was already loaded,")
            print("  or the app serves it from cache. Navigate between sports or")
            print("  build a slip to force real requests.")
        print("  by kind:")
        for k, n in self.by_kind.most_common():
            print(f"    {k:<18} {n}")
        print("  busiest endpoints:")
        for u, n in self.by_url.most_common(12):
            mark = " *" if any(h in u for h in API_HOSTS) else ""
            print(f"    {n:>5}  {u}{mark}")
        if self.interesting:
            print("\n  endpoints whose payload mentions entry/slip/payout:")
            for k, n in self.interesting.most_common(14):
                print(f"    {n:>5}  {k}")
        else:
            print("\n  No endpoint mentioned entry/slip/payout. Build a slip and")
            print("  place an entry while capturing, or the parser has nothing"
                  " to target.")

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None
        if self._slip_fh:
            self._slip_fh.close()
            self._slip_fh = None


async def serve(bridge: PickemBridge, host: str = HOST, port: int = PORT,
                seconds: float | None = None) -> None:
    import websockets
    async with websockets.serve(bridge._serve, host, port, max_size=16 * 1024 * 1024):
        print(f"pickem bridge listening on ws://{host}:{port}")
        print("load the extension, then open https://app.prizepicks.com/")
        if seconds:
            await asyncio.sleep(seconds)
        else:
            print("Ctrl-C to stop.")
            await asyncio.Future()


def _main() -> None:
    ap = argparse.ArgumentParser(description="PrizePicks capture bridge")
    ap.add_argument("--seconds", type=float, default=None)
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()
    b = PickemBridge(bus=Bus(), capture=True)
    try:
        asyncio.run(serve(b, port=args.port, seconds=args.seconds))
    except KeyboardInterrupt:
        pass
    finally:
        b.report()
        b.close()


if __name__ == "__main__":
    _main()
