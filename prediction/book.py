"""Order book state: rebuild a live book from a snapshot plus deltas.

An exchange does not resend the whole book on every change -- it sends one
snapshot, then only what moved. This applies those deltas so we always know the
current best bid, best ask, and the size behind each.

A DROPPED DELTA CORRUPTS, IT DOES NOT DELAY
-------------------------------------------
The only component where losing a message makes state WRONG rather than merely
stale -- and wrong while still looking perfectly plausible. Miss one delta and
the book happily reports a best ask of 55 when it is really 58, with no outward
sign. So a gap latches `healthy = False`, and the only cure is a fresh snapshot.
Nothing downstream may price off an unhealthy book.

SEQUENCE NUMBERS ARE PER-SUBSCRIPTION, NOT PER-MARKET
-----------------------------------------------------
Verified against the live Kalshi feed on 2026-08-26: one counter advances across
the whole subscription, so a single market sees seq 1, then 9, 10, 11 as other
markets consume the numbers in between. Checking `seq == prev + 1` per book
would therefore report a gap on almost every message.

This has a real consequence. Because the counter is shared, a gap tells us we
missed messages but NOT which markets they belonged to -- so every book on that
subscription becomes suspect and all of them must resync. That is why sequence
tracking lives in SequenceTracker at the subscription level and BookStore
exposes mark_all_stale(), rather than each book policing itself.

TWO BID SIDES, NOT A BID AND AN ASK
-----------------------------------
Kalshi quotes YES bids and NO bids; there is no separate ask side, because
selling YES and buying NO are the same trade:

    yes_ask = 100 - best_no_bid

Getting this backwards silently inverts every edge calculation, so raw sides are
stored exactly as the venue sends them and the ask is always derived.

UNITS: prices are INTEGER CENTS (1..99); float prices produce dict keys like
0.57000000000000006. Sizes are FLOAT -- Kalshi quotes fractional size (2.50,
1008.85), so integers would silently truncate resting liquidity.
"""

from __future__ import annotations

from dataclasses import dataclass, field

YES = "yes"
NO = "no"


@dataclass
class GapReport:
    """Result of checking one message's sequence number."""
    ok: bool
    expected: int | None = None
    got: int | None = None

    def __bool__(self) -> bool:
        return self.ok


class SequenceTracker:
    """One monotonic counter for a whole subscription.

    Kalshi advances `seq` once per message across all markets on the
    subscription, so this is the only place a gap can be detected correctly.
    """

    def __init__(self) -> None:
        self.last: int | None = None
        self.gaps_seen = 0

    def check(self, seq: int | None) -> GapReport:
        """Advance the counter. Returns a failing report on a gap."""
        if seq is None:
            return GapReport(ok=True)          # message carries no sequence
        seq = int(seq)
        if self.last is None:
            self.last = seq
            return GapReport(ok=True)
        expected = self.last + 1
        if seq == expected:
            self.last = seq
            return GapReport(ok=True)
        if seq <= self.last:
            # Duplicate or replay. Not a gap -- ignore without resyncing.
            return GapReport(ok=True)
        self.gaps_seen += 1
        self.last = seq                        # resume from here after resync
        return GapReport(ok=False, expected=expected, got=seq)

    def reset(self) -> None:
        self.last = None


@dataclass
class OrderBook:
    """One market's live book. Knows nothing about sequencing -- see above."""

    market_id: str
    yes_bids: dict[int, float] = field(default_factory=dict)   # cents -> size
    no_bids: dict[int, float] = field(default_factory=dict)
    healthy: bool = False          # False until a snapshot arrives
    last_update_ts: float = 0.0
    updates: int = 0

    # ---- mutation ----

    def apply_snapshot(self, yes_levels, no_levels, ts: float = 0.0) -> None:
        """Replace all state. A snapshot IS the truth and repairs any gap."""
        self.yes_bids = {int(p): float(s) for p, s in yes_levels if float(s) > 0}
        self.no_bids = {int(p): float(s) for p, s in no_levels if float(s) > 0}
        self.healthy = True
        self.last_update_ts = ts or self.last_update_ts
        self.updates += 1

    def apply_delta(self, side: str, price: int, delta: float,
                    ts: float = 0.0) -> bool:
        """Apply one incremental change. `delta` is a SIGNED size change.

        Refused while unhealthy: layering changes onto state known to be wrong
        produces a book that looks repaired but isn't.
        """
        if not self.healthy:
            return False
        levels = self.yes_bids if side == YES else self.no_bids
        price = int(price)
        new_size = levels.get(price, 0.0) + float(delta)
        if new_size > 1e-9:
            levels[price] = new_size
        else:
            # Level emptied. Removed rather than stored as 0 so max()/min()
            # over the keys stays correct without filtering on every read.
            levels.pop(price, None)
        self.last_update_ts = ts or self.last_update_ts
        self.updates += 1
        return True

    def mark_stale(self) -> None:
        """Force a resync -- a sequence gap, or the bus reporting dropped msgs."""
        self.healthy = False

    # ---- derived views ----

    @property
    def best_yes_bid(self) -> int | None:
        """Highest price someone will BUY yes at. You sell into this."""
        return max(self.yes_bids) if self.yes_bids else None

    @property
    def best_yes_ask(self) -> int | None:
        """Cheapest price you can BUY yes at, derived from the best NO bid."""
        return (100 - max(self.no_bids)) if self.no_bids else None

    @property
    def bid_size(self) -> float:
        b = self.best_yes_bid
        return self.yes_bids.get(b, 0.0) if b is not None else 0.0

    @property
    def ask_size(self) -> float:
        return self.no_bids.get(max(self.no_bids), 0.0) if self.no_bids else 0.0

    @property
    def spread(self) -> int | None:
        b, a = self.best_yes_bid, self.best_yes_ask
        return (a - b) if (b is not None and a is not None) else None

    @property
    def mid(self) -> float | None:
        b, a = self.best_yes_bid, self.best_yes_ask
        return (a + b) / 2.0 if (b is not None and a is not None) else None

    def depth_within(self, cents: int) -> tuple[float, float]:
        """(bid_size, ask_size) resting within `cents` of the touch.

        Top-of-book size overstates what you can trade: what matters is how much
        sits inside the price range you would still accept.
        """
        b, a = self.best_yes_bid, self.best_yes_ask
        bid_depth = sum(s for p, s in self.yes_bids.items()
                        if b is not None and p >= b - cents)
        ask_depth = sum(s for p, s in self.no_bids.items()
                        if a is not None and (100 - p) <= a + cents)
        return bid_depth, ask_depth

    def tradeable(self) -> bool:
        return (self.healthy and self.best_yes_bid is not None
                and self.best_yes_ask is not None)

    def summary(self) -> dict:
        return {"market_id": self.market_id, "healthy": self.healthy,
                "yes_bid": self.best_yes_bid, "bid_size": self.bid_size,
                "yes_ask": self.best_yes_ask, "ask_size": self.ask_size,
                "spread": self.spread, "mid": self.mid, "updates": self.updates}

    def __str__(self) -> str:
        if not self.tradeable():
            return f"{self.market_id}: <not tradeable, healthy={self.healthy}>"
        return (f"{self.market_id}: {self.best_yes_bid}c x{self.bid_size:g} / "
                f"{self.best_yes_ask}c x{self.ask_size:g}  spread {self.spread}c")


class BookStore:
    """Every book on one subscription, plus that subscription's sequence."""

    def __init__(self) -> None:
        self.books: dict[str, OrderBook] = {}
        self.seq = SequenceTracker()

    def get(self, market_id: str) -> OrderBook:
        b = self.books.get(market_id)
        if b is None:
            b = OrderBook(market_id=market_id)
            self.books[market_id] = b
        return b

    def mark_all_stale(self) -> None:
        """A shared-counter gap means we cannot tell WHICH markets we missed,
        so every book on the subscription must resync."""
        for b in self.books.values():
            b.mark_stale()

    def unhealthy(self) -> list[str]:
        return sorted(m for m, b in self.books.items() if not b.healthy)

    def tradeable(self) -> list[OrderBook]:
        return [b for b in self.books.values() if b.tradeable()]


if __name__ == "__main__":
    # --- sequence tracking is per-subscription -------------------------------
    t = SequenceTracker()
    assert t.check(1) and t.check(2) and t.check(3)
    g = t.check(9)
    assert not g and g.expected == 4 and g.got == 9, (g.expected, g.got)
    assert t.check(10), "must resume cleanly from the observed seq after a gap"
    assert t.check(10), "a duplicate must not be treated as a gap"

    # Interleaved markets sharing one counter -- the real Kalshi pattern.
    t2 = SequenceTracker()
    for s in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11):
        assert t2.check(s), f"interleaved markets must not false-positive at {s}"
    assert t2.gaps_seen == 0

    # --- book mechanics ------------------------------------------------------
    b = OrderBook("KXMLBGAME-26AUG282215AZSF-AZ")
    assert not b.apply_delta(YES, 54, 100), "delta before snapshot is refused"

    # Real shape from the live feed: yes bid 47, no bid 46 -> yes ask 54.
    b.apply_snapshot([(47, 41.0), (46, 41.0), (1, 58205.0)],
                     [(46, 1076.0), (45, 1008.85), (1, 58405.0)])
    assert b.best_yes_bid == 47 and b.bid_size == 41.0
    assert b.best_yes_ask == 54, f"ask must derive from best NO bid, got {b.best_yes_ask}"
    assert b.ask_size == 1076.0
    assert b.spread == 7, "the live AZ market really was 7c wide"

    # Fractional sizes must survive -- Kalshi quotes 2.50, 1008.85.
    assert b.apply_delta(NO, 45, -0.85)
    assert b.no_bids[45] == 1008.0, b.no_bids[45]
    assert b.apply_delta(YES, 48, 2.5)
    assert b.best_yes_bid == 48 and b.bid_size == 2.5

    # Emptying the best NO level steps the ask.
    assert b.apply_delta(NO, 46, -1076.0)
    assert 46 not in b.no_bids and b.best_yes_ask == 55

    # --- a shared-counter gap poisons EVERY book -----------------------------
    store = BookStore()
    for mkt in ("A", "B"):
        store.get(mkt).apply_snapshot([(50, 10.0)], [(49, 10.0)])
    assert len(store.tradeable()) == 2
    assert store.seq.check(1) and store.seq.check(2)
    if not store.seq.check(7):
        store.mark_all_stale()
    assert store.unhealthy() == ["A", "B"], \
        "a gap on a shared counter must invalidate every market, not just one"
    assert store.tradeable() == []
    # ...and the stale numbers still look fine. That is the trap.
    assert store.get("A").best_yes_bid == 50

    store.get("A").apply_snapshot([(51, 5.0)], [(48, 5.0)])
    assert store.unhealthy() == ["B"], "each book repairs on its own snapshot"

    print("book self-tests passed")
    print(" ", b)
    print("  seq: per-SUBSCRIPTION; a gap marks all books stale until resnapshot")
