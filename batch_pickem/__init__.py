"""Capability 1: pick'em batch scanning (PrizePicks).

Fixed-multiplier pick'em. PrizePicks pays one flat multiplier per entry size
regardless of WHICH legs you picked (see payouts.py), which prices every leg
as a coin flip and assumes the legs are independent. Both assumptions are
what this package attacks.

That structure is also why the edge is where it is. Measured on the
2026-08-25 board, ZERO of 369 usable standard legs cleared the 0.5665 per-leg
break-even for a 3-pick on their own -- the board is tiered so no standard leg
is individually good enough. So the +EV entries come from correlation (team
stacks beating the independence assumption), promo/flash discounts, and
goblin/demon tier mispricing -- never from simply picking "good" legs.

Entries here are fire-and-forget: once placed there is no exit, which is why
nothing in this package tracks a position. Prediction markets are tradeable,
so that logic lives in prediction/ and shared/ instead.
"""
