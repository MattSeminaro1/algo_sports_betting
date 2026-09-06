"""Kalshi market-data WebSocket: signed handshake, order book stream, reconnect.

Kalshi authenticates the CONNECTION, not the subscription -- even the public
market-data channels require RSA-PSS signed headers on the upgrade request. The
signature covers `timestamp_ms + HTTP_METHOD + path`, so it cannot be replayed
against a different endpoint.

Feeds Envelopes onto the bus; it does not own book state or make decisions.
That separation is what lets the same downstream code run off replayed history.

RESYNC
------
When a sequence gap is detected the book latches unhealthy, and the only repair
is a fresh snapshot. Kalshi re-sends a snapshot on resubscribe, so recovery is:
unsubscribe -> subscribe -> snapshot arrives -> book healthy again. Deltas that
arrive in between are refused by OrderBook rather than layered onto known-bad
state.

A NOTE ON WHAT IS VERIFIED AND WHAT IS NOT
------------------------------------------
The handshake signing scheme is verified locally (see shared/config.py tests).
The exact message envelope -- field names, whether `seq` is per-market or
per-subscription -- is written from Kalshi's published docs and has NOT yet been
checked against a live socket. Hence `--inspect`, which dumps raw frames without
interpreting them. Run that first; it is the cheapest way to find out where the
docs and reality disagree.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
from collections.abc import Iterable

from shared.bus import Bus
from shared.config import require_kalshi_credentials
from shared.envelope import BOOK_DELTA, BOOK_SNAPSHOT, make

WS_URL = "wss://api.elections.kalshi.com/trade-api/ws/v2"
WS_PATH = "/trade-api/ws/v2"
VENUE = "kalshi"


def _cents(v) -> int | None:
    """Kalshi price -> integer cents.

    The wire carries decimal dollar STRINGS ("0.4700"). Rounding rather than
    truncating matters: int(0.47 * 100) is 46 on a binary float, which would
    quietly shift every price down a cent.
    """
    if v is None:
        return None
    return round(float(v) * 100)


def _size(v) -> float:
    """Kalshi size -> float. Fractional resting size is real (2.50, 1008.85),
    so this must not be an int."""
    return 0.0 if v is None else float(v)


def _levels(raw) -> list[tuple[int, float]]:
    """[["0.4700","41.00"], ...] -> [(47, 41.0), ...]"""
    if not raw:
        return []
    return [(_cents(p), _size(s)) for p, s in raw]


def sign_headers(key_id: str, pem: str, method: str = "GET", path: str = WS_PATH) -> dict:
    """Kalshi auth headers for one request.

    Signs `timestamp_ms + METHOD + path` with RSA-PSS/SHA-256. The salt length
    must equal the digest length; a different salt length produces a signature
    that verifies locally but is rejected by Kalshi, which is a miserable bug to
    chase, so it is spelled out rather than left to a default.
    """
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    ts = str(int(time.time() * 1000))
    key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    sig = key.sign(
        (ts + method + path).encode("utf-8"),
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                    salt_length=hashes.SHA256().digest_size),
        hashes.SHA256(),
    )
    return {
        "KALSHI-ACCESS-KEY": key_id,
        "KALSHI-ACCESS-TIMESTAMP": ts,
        "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode("ascii"),
    }


class KalshiWS:
    """One connection's lifecycle: connect, subscribe, stream, reconnect."""

    def __init__(self, bus: Bus, market_tickers: Iterable[str],
                 key_id: str | None = None, pem: str | None = None,
                 url: str = WS_URL):
        self.bus = bus
        self.tickers = list(market_tickers)
        self.url = url
        if key_id is None or pem is None:
            key_id, pem = require_kalshi_credentials()
        self.key_id, self.pem = key_id, pem
        self._next_id = 1
        self.connected = False
        self.messages = 0
        self.unknown_types: dict[str, int] = {}
        self._resync: set[str] = set()

    # ---- protocol ----

    def _cmd(self, cmd: str, params: dict) -> str:
        msg = {"id": self._next_id, "cmd": cmd, "params": params}
        self._next_id += 1
        return json.dumps(msg)

    def request_resync(self, market_ticker: str) -> None:
        """Ask for a fresh snapshot for one market (book detected a gap)."""
        self._resync.add(market_ticker)

    def _parse(self, raw: str):
        """Kalshi frame -> Envelope, or None if it carries no market data.

        Field names below were read off the LIVE feed on 2026-08-26, not from
        the docs -- the docs describe `yes`/`no` arrays of integer cents, and
        the wire actually carries `yes_dollars_fp`/`no_dollars_fp` holding
        decimal STRINGS. See _cents() / _size().

        Deliberately tolerant: an unrecognised type is counted and skipped
        rather than raised. A feed that dies because the venue added a field is
        worse than one that logs a surprise and keeps collecting.
        """
        try:
            d = json.loads(raw)
        except json.JSONDecodeError:
            return None

        mtype = d.get("type")
        body = d.get("msg") or {}
        seq = d.get("seq")
        ticker = body.get("market_ticker") or body.get("ticker") or ""

        if mtype == "orderbook_snapshot":
            # Snapshots carry no timestamp of their own, so source_ts defaults
            # to ingest_ts rather than inventing a precision we don't have.
            return make(VENUE, BOOK_SNAPSHOT, ticker, {
                "yes": _levels(body.get("yes_dollars_fp") or body.get("yes")),
                "no": _levels(body.get("no_dollars_fp") or body.get("no")),
            }, seq=seq)

        if mtype == "orderbook_delta":
            ts_ms = body.get("ts_ms")
            return make(VENUE, BOOK_DELTA, ticker, {
                "side": body.get("side"),
                "price": _cents(body.get("price_dollars", body.get("price"))),
                "delta": _size(body.get("delta_fp", body.get("delta"))),
            }, seq=seq, source_ts=(ts_ms / 1000.0) if ts_ms else None)

        if mtype in ("subscribed", "unsubscribed", "ok", "pong"):
            return None
        if mtype == "error":
            print(f"  kalshi error frame: {d}")
            return None

        self.unknown_types[str(mtype)] = self.unknown_types.get(str(mtype), 0) + 1
        return None

    # ---- connection ----

    async def _session(self) -> None:
        from websockets.asyncio.client import connect

        headers = sign_headers(self.key_id, self.pem)
        async with connect(self.url, additional_headers=headers,
                           open_timeout=20, ping_interval=10) as ws:
            self.connected = True
            await ws.send(self._cmd("subscribe", {
                "channels": ["orderbook_delta"],
                "market_tickers": self.tickers,
            }))
            print(f"  subscribed to {len(self.tickers)} market(s)")

            async for raw in ws:
                self.messages += 1
                env = self._parse(raw if isinstance(raw, str) else raw.decode())
                if env is not None:
                    self.bus.publish(env)

                # Service resync requests on the same connection.
                if self._resync:
                    pending, self._resync = sorted(self._resync), set()
                    await ws.send(self._cmd("subscribe", {
                        "channels": ["orderbook_delta"],
                        "market_tickers": pending,
                    }))
                    print(f"  resync requested for {pending}")

    async def run(self, max_attempts: int | None = None) -> None:
        """Stay connected. Exponential backoff, capped, reset on success.

        Capped because an unbounded backoff eventually sleeps for hours and the
        feed silently never returns; reset on success so a stable connection
        doesn't inherit penalties from an outage last week.
        """
        delay, attempt = 1.0, 0
        while max_attempts is None or attempt < max_attempts:
            attempt += 1
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.connected = False
                print(f"  kalshi ws disconnected ({type(e).__name__}: {str(e)[:120]}); "
                      f"retry in {delay:.0f}s")
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60.0)
            else:
                self.connected = False
                delay = 1.0


async def inspect(tickers: list[str], limit: int = 25) -> None:
    """Dump raw frames without interpreting them.

    The point is to see what Kalshi ACTUALLY sends -- field names, and crucially
    whether `seq` advances per-market or per-subscription, which decides whether
    OrderBook's gap detection is keyed correctly.
    """
    from websockets.asyncio.client import connect

    key_id, pem = require_kalshi_credentials()
    headers = sign_headers(key_id, pem)
    print(f"connecting to {WS_URL}")
    async with connect(WS_URL, additional_headers=headers, open_timeout=20) as ws:
        print("connected; subscribing")
        await ws.send(json.dumps({"id": 1, "cmd": "subscribe", "params": {
            "channels": ["orderbook_delta"], "market_tickers": tickers}}))
        seqs: dict[str, list] = {}
        for i in range(limit):
            raw = await asyncio.wait_for(ws.recv(), timeout=30)
            text = raw if isinstance(raw, str) else raw.decode()
            print(f"\n[{i:02d}] {text[:400]}")
            try:
                d = json.loads(text)
                t = d.get("type")
                m = (d.get("msg") or {}).get("market_ticker", "-")
                if d.get("seq") is not None:
                    seqs.setdefault(m, []).append(d["seq"])
                print(f"     type={t} market={m} seq={d.get('seq')}")
            except json.JSONDecodeError:
                pass
        print("\nseq progression per market (is it per-market or global?):")
        for m, s in seqs.items():
            print(f"  {m:<32} {s[:12]}")


def _main() -> int:
    ap = argparse.ArgumentParser(description="Kalshi market data WebSocket")
    ap.add_argument("--inspect", action="store_true",
                    help="dump raw frames to learn the real message shape")
    ap.add_argument("--tickers", nargs="*", default=None,
                    help="market tickers; default = open MLB game markets")
    ap.add_argument("--limit", type=int, default=25)
    ap.add_argument("--seconds", type=float, default=30.0)
    args = ap.parse_args()

    tickers = args.tickers
    if not tickers:
        from prediction.kalshi import SERIES, fetch_series_markets
        ms = fetch_series_markets(SERIES["mlb_game"])
        tickers = [m.ticker for m in ms[:8]]
        print(f"discovered {len(ms)} open MLB markets; using {len(tickers)}")
    if not tickers:
        print("no open markets found -- nothing to subscribe to")
        return

    if args.inspect:
        asyncio.run(inspect(tickers, args.limit))
        return 0

    status: dict = {"rc": 0}

    async def run_briefly() -> None:
        """Full path: socket -> bus -> book state + event log."""
        from shared.envelope import BOOK_DELTA as _D, BOOK_SNAPSHOT as _S
        from shared.eventlog import EventLog

        from prediction.book import BookStore

        bus = Bus()
        book_sub = bus.subscribe_ordered("book")
        log_sub = bus.subscribe_all("eventlog")
        store = BookStore()
        log = EventLog()
        ws = KalshiWS(bus, tickers)

        async def book_consumer() -> None:
            while True:
                env = await book_sub.get()
                # One shared counter across the subscription: a gap means we
                # cannot tell which markets we missed, so all of them resync.
                gap = store.seq.check(env.seq)
                if not gap:
                    print(f"  !! seq gap: expected {gap.expected}, got {gap.got} "
                          f"-> resyncing all {len(store.books)} books")
                    store.mark_all_stale()
                    for m in store.unhealthy():
                        ws.request_resync(m)
                b = store.get(env.venue_id)
                if env.kind == _S:
                    b.apply_snapshot(env.payload["yes"], env.payload["no"],
                                     ts=env.source_ts)
                elif env.kind == _D:
                    b.apply_delta(env.payload["side"], env.payload["price"],
                                  env.payload["delta"], ts=env.source_ts)

        failed: dict = {"error": None, "lost": 0}

        async def log_consumer() -> None:
            while True:
                env = await log_sub.get()
                try:
                    log.append(env)
                except Exception as e:  # noqa: BLE001
                    # Unguarded, this killed the task and nothing watched it:
                    # frames kept arriving, the summary still printed a frame
                    # count, and the process exited 0 having stopped writing.
                    # Same shape as run/stream.py and parlay_ws --log.
                    failed["error"] = failed["error"] or e
                    failed["lost"] += 1

        tasks = [asyncio.create_task(t) for t in
                 (ws.run(), book_consumer(), log_consumer())]
        await asyncio.sleep(args.seconds)
        for t in tasks:
            t.cancel()
        log.close()

        print(f"\n{ws.messages} frames | {bus.published} published | "
              f"{log.written} logged | {store.seq.gaps_seen} seq gaps")
        if failed["error"] is not None:
            print(f"!! LOST {failed['lost']:,} events: {failed['error']!r}")
            status["rc"] = 1
        if ws.unknown_types:
            print(f"unrecognised frame types: {ws.unknown_types}")
        print("\nlive books:")
        for b in sorted(store.books.values(), key=lambda x: x.market_id):
            print(f"  {b}")
        print(f"\nbus health: {bus.health()['subscribers']}")

    # The status is carried in a dict rather than returned through the
    # coroutine, so Ctrl+C cannot lose it -- that is exactly how parlay_ws's
    # exit code went missing on the only path it was ever used on.
    try:
        asyncio.run(run_briefly())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    return status["rc"]


if __name__ == "__main__":
    raise SystemExit(_main())
