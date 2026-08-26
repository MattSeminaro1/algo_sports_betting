"""The one message shape every producer emits and every consumer reads.

Three venues speak three different languages -- Kalshi sends sequenced order
book deltas, DKeX sends whatever its web app streams, ParlayAPI sends odds.
Normalising them at the edge means everything downstream (log, book state,
signal engine, replay) is written against ONE shape.

TWO TIMESTAMPS, AND THEY ARE NOT INTERCHANGEABLE
------------------------------------------------
  source_ts  when the VENUE says the thing happened
  ingest_ts  when WE actually received it

Both are recorded on every message because they answer different questions:

  * `ingest_ts` is what your system KNEW and WHEN. Replay must run in this
    order -- see eventlog.replay(). If venue A stamps 10:00:00 but reaches you
    at 10:00:05, while venue B stamps 10:00:03 and reaches you at 10:00:04,
    then in real life you learned B first. Replaying in source_ts order would
    hand you A first and let the engine act on information it did not yet
    have. That is lookahead bias, and it is the single most common way a
    backtest lies to you.

  * `source_ts` is for measuring the world: how stale a quote is, and how much
    latency sits between the venue and us (see `latency`). Useful for analysis,
    wrong for ordering.

RAW ID IS THE SOURCE OF TRUTH, CANONICAL KEY IS DERIVED
-------------------------------------------------------
`venue_id` is whatever the venue calls this market, stored verbatim and never
"cleaned". `market_key` is our cross-venue canonical name and is allowed to be
None. Cross-venue resolution is fuzzy, so it WILL have bugs; keeping the raw id
means a resolver fix can be replayed over history instead of invalidating it.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from typing import Any

# Message kinds. Producers must use these rather than inventing strings, so a
# consumer can switch on `kind` without knowing which venue it came from.
BOOK_SNAPSHOT = "book_snapshot"   # full book state; resets any local copy
BOOK_DELTA = "book_delta"         # incremental change; ORDER-SENSITIVE
QUOTE = "quote"                   # a price with no book behind it (DKeX, odds)
TRADE = "trade"                   # an execution printed by the venue
HEARTBEAT = "heartbeat"           # liveness only; carries no market data

KINDS = {BOOK_SNAPSHOT, BOOK_DELTA, QUOTE, TRADE, HEARTBEAT}


def now_ts() -> float:
    """UTC epoch seconds. One clock for the whole system.

    time.time() rather than monotonic: these values are persisted and compared
    across processes and runs, which a monotonic clock cannot do.
    """
    return time.time()


@dataclass(frozen=True)
class Envelope:
    """One observation from one venue.

    Frozen on purpose. Once an event is published it is history -- a consumer
    that mutated it would change what other consumers (and the log) see.
    """

    venue: str                    # "kalshi" | "dkex" | "parlayapi" | "prizepicks"
    kind: str                     # one of KINDS
    venue_id: str                 # raw venue market identifier, verbatim
    source_ts: float
    ingest_ts: float
    payload: dict[str, Any]
    seq: int | None = None        # venue sequence number, for gap detection
    market_key: str | None = None # canonical cross-venue key; may be None

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown kind {self.kind!r}; expected one of {sorted(KINDS)}")

    # ---- derived ----

    @property
    def latency(self) -> float:
        """Seconds between the venue stamping this and us receiving it.

        Includes real network delay AND clock skew between us and the venue, so
        it can be negative if their clock runs ahead. Treat it as a diagnostic,
        not a measurement -- a sudden jump usually means a slow feed, and a
        persistent offset means skew.
        """
        return self.ingest_ts - self.source_ts

    def age(self, now: float | None = None) -> float:
        """Seconds since WE received this -- FEED LIVENESS.

        Answers "is the connection alive?". Use it to detect a dead feed, which
        is the failure that looks identical to a quiet market.
        """
        return (now if now is not None else now_ts()) - self.ingest_ts

    def staleness(self, now: float | None = None) -> float:
        """Seconds since the VENUE produced this -- PRICE CURRENCY.

        Answers "is this price still good?", which is NOT the same question as
        age(), and conflating them is dangerous in exactly the case that
        matters. The DKeX bridge went down during a 2026-08-26 collection run;
        the extension buffered frames and flushed them all on reconnect, so
        eight quotes arrived with ingest_ts of "now" and source_ts 61 seconds
        earlier. age() called them fresh. They were a minute old.

        A signal engine must check BOTH: age() to know the feed is alive, and
        staleness() to know the price is current. A buffered replay after a
        reconnect passes the first and fails the second.
        """
        return (now if now is not None else now_ts()) - self.source_ts

    @property
    def buffered(self) -> bool:
        """True when this arrived far later than the venue produced it.

        Marks data that survived a disconnect. Real feed latency is
        milliseconds (Kalshi measured at 6ms median); anything past 5 seconds
        means it sat in a queue somewhere.
        """
        return self.latency > 5.0

    def with_market_key(self, key: str | None) -> "Envelope":
        """Copy carrying a resolved canonical key. Used by the resolver and, on
        replay, to re-resolve history with fixed mapping logic."""
        return replace(self, market_key=key)

    # ---- serialization ----

    def to_json(self) -> str:
        # Explicit dict rather than asdict(): this is a wire/disk format, so it
        # should break loudly if a field is added without a migration thought.
        return json.dumps({
            "venue": self.venue,
            "kind": self.kind,
            "venue_id": self.venue_id,
            "source_ts": self.source_ts,
            "ingest_ts": self.ingest_ts,
            "seq": self.seq,
            "market_key": self.market_key,
            "payload": self.payload,
        }, separators=(",", ":"))

    @classmethod
    def from_json(cls, line: str) -> "Envelope":
        d = json.loads(line)
        return cls(
            venue=d["venue"], kind=d["kind"], venue_id=d["venue_id"],
            source_ts=d["source_ts"], ingest_ts=d["ingest_ts"],
            payload=d.get("payload") or {}, seq=d.get("seq"),
            market_key=d.get("market_key"),
        )


def make(venue: str, kind: str, venue_id: str, payload: dict,
         source_ts: float | None = None, seq: int | None = None,
         market_key: str | None = None) -> Envelope:
    """Build an Envelope, stamping ingest_ts now.

    source_ts defaults to ingest_ts for venues that don't timestamp their
    messages (DKeX's web stream may not). That makes latency read as 0 rather
    than pretending to a precision we don't have.
    """
    ing = now_ts()
    return Envelope(venue=venue, kind=kind, venue_id=venue_id,
                    source_ts=source_ts if source_ts is not None else ing,
                    ingest_ts=ing, payload=payload, seq=seq, market_key=market_key)


if __name__ == "__main__":
    e = make("kalshi", BOOK_DELTA, "KXMLBGAME-NYY", {"side": "yes", "price": 0.55},
             source_ts=now_ts() - 0.25, seq=42)
    assert e.latency > 0.2, e.latency
    assert e.age(e.ingest_ts + 3.0) == 3.0
    assert not e.buffered, "a quarter-second is normal latency, not buffering"

    # The buffered-flush trap, from a real 2026-08-26 collection run: the DKeX
    # bridge went down, the extension buffered, and eight quotes arrived with
    # ingest_ts of "now" and source_ts 61 seconds earlier.
    base = now_ts()
    stale = Envelope(venue="dkex", kind=QUOTE, venue_id="S1",
                     source_ts=base - 61.4, ingest_ts=base,
                     payload={"true_odds": 2.0})
    assert stale.age(base) == 0.0, "age() sees it as just-arrived -- and that is the trap"
    assert abs(stale.staleness(base) - 61.4) < 0.01, "staleness() must see the real age"
    assert stale.buffered, "61s latency must be flagged as buffered"
    # A feed-liveness check alone would wave this through.
    assert stale.age(base) < 2.0 < stale.staleness(base)

    round_tripped = Envelope.from_json(e.to_json())
    assert round_tripped == e, "envelope must survive a disk round trip unchanged"

    keyed = e.with_market_key("mlb:2026-08-26:NYY@LAD:winner:NYY")
    assert keyed.market_key is not None and e.market_key is None, "must not mutate"

    try:
        make("kalshi", "nonsense", "X", {})
    except ValueError:
        pass
    else:
        raise AssertionError("unknown kind must be rejected")

    print("envelope self-tests passed")
    print(f"  latency {e.latency:.3f}s   json {len(e.to_json())} bytes")
