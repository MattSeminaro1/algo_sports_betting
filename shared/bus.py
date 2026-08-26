"""In-process pub/sub: one publish, a copy to every subscriber.

Producers read sockets and publish. Nothing else. A producer that called its
consumers directly would stall on the slowest of them -- and a WebSocket you
are not reading is a WebSocket that buffers, falls behind, and disconnects.

BACKPRESSURE IS NOT ONE POLICY
------------------------------
"What happens when a consumer falls behind" has three different right answers
here, because losing a message means something different to each consumer:

  subscribe_all      unbounded, never drops.
                     For the EVENT LOG. It is the source of truth and the thing
                     replay depends on; a dropped message is data that never
                     existed. Keep its work trivial (append + flush) so it
                     cannot be the thing that falls behind.

  subscribe_ordered  bounded; on overflow FLAGS itself rather than quietly
                     dropping. For BOOK STATE. Order book deltas are sequenced:
                     miss one and the book is not stale, it is WRONG -- and it
                     will keep serving plausible-looking wrong numbers. So
                     overflow sets `overflowed`, the consumer sees it, and
                     resyncs from a fresh snapshot.

  subscribe_latest   conflated: newest wins, per market. For the SIGNAL ENGINE.
                     If three prices for one market queue up while the engine
                     is busy, the first two are already superseded. Dropping
                     them is not data loss, it is correct.

Note what subscribe_latest is NOT: a bounded queue that drops on full. That
keeps the OLDEST and discards the NEWEST -- exactly backwards for prices.
Conflation keeps the newest and drops the superseded, and it does so PER
MARKET, so a busy market cannot starve a quiet one.
"""

from __future__ import annotations

import asyncio
from collections.abc import Hashable

from shared.envelope import Envelope


def _conflation_key(env: Envelope) -> Hashable:
    """What counts as "the same thing, updated".

    Keyed on the raw venue id, not market_key: market_key is derived and may be
    None, and conflating two unresolved markets together would silently merge
    unrelated instruments.
    """
    return (env.venue, env.venue_id)


class Subscription:
    """Unbounded delivery. Never drops."""

    def __init__(self, name: str):
        self.name = name
        self.queue: asyncio.Queue[Envelope] = asyncio.Queue()
        self.delivered = 0
        self.dropped = 0

    def offer(self, env: Envelope) -> None:
        self.queue.put_nowait(env)
        self.delivered += 1

    async def get(self) -> Envelope:
        return await self.queue.get()

    @property
    def backlog(self) -> int:
        return self.queue.qsize()


class OrderedSubscription(Subscription):
    """Bounded, order-critical delivery.

    On overflow it does not pretend everything is fine: `overflowed` latches
    True and stays True until the consumer acknowledges it by resyncing.
    """

    def __init__(self, name: str, maxsize: int = 10_000):
        super().__init__(name)
        self.queue = asyncio.Queue(maxsize=maxsize)
        self.overflowed = False

    def offer(self, env: Envelope) -> None:
        try:
            self.queue.put_nowait(env)
            self.delivered += 1
        except asyncio.QueueFull:
            self.overflowed = True
            self.dropped += 1

    def acknowledge_resync(self) -> None:
        """Consumer has rebuilt from a fresh snapshot; the gap is repaired."""
        self.overflowed = False


class ConflatingSubscription(Subscription):
    """Latest-value-per-market delivery. Supersedes rather than queues."""

    def __init__(self, name: str):
        super().__init__(name)
        self._latest: dict[Hashable, Envelope] = {}
        self._ready = asyncio.Event()

    def offer(self, env: Envelope) -> None:
        key = _conflation_key(env)
        if key in self._latest:
            self.dropped += 1        # superseded, not lost
        self._latest[key] = env
        self.delivered += 1
        self._ready.set()

    async def drain(self) -> list[Envelope]:
        """Wait for at least one update, then take everything pending.

        Returns one envelope per market -- the newest for each -- so a consumer
        that was busy handles each market once rather than replaying a burst.
        """
        await self._ready.wait()
        self._ready.clear()
        pending = list(self._latest.values())
        self._latest.clear()
        return pending

    async def get(self) -> Envelope:
        raise NotImplementedError("conflating subscriptions use drain(), not get()")

    @property
    def backlog(self) -> int:
        return len(self._latest)


class Bus:
    """The broker. Copies each published message to every subscriber.

    It never inspects payloads -- the broker cares about delivery, the consumer
    cares about meaning.
    """

    def __init__(self) -> None:
        self._subs: dict[str, Subscription] = {}
        self.published = 0

    def _add(self, sub: Subscription) -> Subscription:
        if sub.name in self._subs:
            raise ValueError(f"duplicate subscriber name: {sub.name!r}")
        self._subs[sub.name] = sub
        return sub

    def subscribe_all(self, name: str) -> Subscription:
        return self._add(Subscription(name))

    def subscribe_ordered(self, name: str, maxsize: int = 10_000) -> OrderedSubscription:
        return self._add(OrderedSubscription(name, maxsize))          # type: ignore[return-value]

    def subscribe_latest(self, name: str) -> ConflatingSubscription:
        return self._add(ConflatingSubscription(name))                # type: ignore[return-value]

    def publish(self, env: Envelope) -> None:
        """Synchronous on purpose: offering to every subscriber is non-blocking,
        so a producer never awaits a consumer. That is the entire point."""
        self.published += 1
        for sub in self._subs.values():
            sub.offer(env)

    def health(self) -> dict:
        return {
            "published": self.published,
            "subscribers": {
                s.name: {"delivered": s.delivered, "dropped": s.dropped,
                         "backlog": s.backlog,
                         **({"overflowed": s.overflowed}
                            if isinstance(s, OrderedSubscription) else {})}
                for s in self._subs.values()
            },
        }


if __name__ == "__main__":
    from shared.envelope import QUOTE, make

    async def main() -> None:
        bus = Bus()
        log = bus.subscribe_all("eventlog")
        book = bus.subscribe_ordered("book", maxsize=2)
        sig = bus.subscribe_latest("signal")

        # Five updates: three for one market, two for another.
        for i in range(3):
            bus.publish(make("kalshi", QUOTE, "MKT_A", {"p": 0.50 + i / 100}))
        for i in range(2):
            bus.publish(make("kalshi", QUOTE, "MKT_B", {"p": 0.70 + i / 100}))

        assert log.backlog == 5, "unbounded subscriber must hold everything"
        assert book.overflowed is True, "maxsize=2 with 5 messages must flag overflow"
        assert book.dropped == 3

        pending = await sig.drain()
        assert len(pending) == 2, f"conflated to one per market, got {len(pending)}"
        by_id = {e.venue_id: e.payload["p"] for e in pending}
        assert abs(by_id["MKT_A"] - 0.52) < 1e-9, f"must keep NEWEST, got {by_id['MKT_A']}"
        assert abs(by_id["MKT_B"] - 0.71) < 1e-9
        assert sig.dropped == 3, "superseded updates counted, not silently lost"

        book.acknowledge_resync()
        assert book.overflowed is False

        # A slow consumer must not stall the producer.
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        for _ in range(1000):
            bus.publish(make("dkex", QUOTE, "D", {"p": 0.5}))
        assert loop.time() - t0 < 0.5, "publish must never block on consumers"

        print("bus self-tests passed")
        h = bus.health()
        print(f"  published {h['published']}")
        for name, st in h["subscribers"].items():
            print(f"  {name:<9} delivered={st['delivered']:<5} dropped={st['dropped']:<5} "
                  f"backlog={st['backlog']}")

    asyncio.run(main())
