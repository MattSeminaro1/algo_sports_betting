"""Capability 2 + 3: prediction markets.

A prediction-market contract settles at $1 or $0, so its price IS a
probability -- directly comparable to a devigged sportsbook consensus from
shared/feeds/. That comparison is the entire edge model here, and it is the
same one in both directions:

  buy  when the market's ask is BELOW our reference probability
  sell when the market's bid is ABOVE it

Two venues, differing only in how an order reaches the market:

  dkex    DraftKings Predictions (CFTC-regulated, launched 2026-06-26 on the
          Railbird license). No public API, so this half is ADVISORY: a local
          WebSocket server pushes signals to a browser extension that shows
          what to place and when to exit. The human places every order.

  kalshi  Documented public trading API, so this half can be fully automated.

The advisory venue is not the weaker one. Kalshi's book is arbitraged against
sportsbooks by algorithmic traders within seconds; DKeX's cannot be, so a
mispricing there survives long enough for a person to act on it.
"""
