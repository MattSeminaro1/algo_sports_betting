"""PrizePicks payout tables.

THESE NUMBERS ARE LOAD-BEARING AND VARY BY REGION/PROMO. They are the single
biggest input to every EV calculation, so verify them against what your own
account actually shows before trusting any recommendation, and edit here if
they differ. Values below are the widely-published US standard tables.

Two entry types:
  POWER  -- every leg must hit; one multiplier paid iff all correct, else 0.
  FLEX   -- partial payouts: a schedule of multipliers keyed by #correct.

Multipliers are returned as *total return multiple on stake* (e.g. 3.0 means
a $10 entry returns $30, a $20 net profit... i.e. profit = stake*(mult-1)).
"""

from __future__ import annotations

from dataclasses import dataclass

# ---- POWER: {num_legs: all_correct_multiplier} ----
# 3-leg: user's app displayed 5.5x on two separate all-standard-ish 3-leg
# Power entries (2026-07-08 and 07-09, Texas). Published tables say 5x; the
# observed display wins. Keep verifying displays against this table.
POWER_MULT: dict[int, float] = {
    2: 3.0,
    3: 5.5,
    4: 10.0,
    5: 20.0,
    6: 37.5,
}

# ---- FLEX: {num_legs: {num_correct: multiplier}} ----
# Any #correct not listed pays 0.
FLEX_MULT: dict[int, dict[int, float]] = {
    3: {3: 2.25, 2: 1.25},
    4: {4: 5.0, 3: 1.5},
    5: {5: 10.0, 4: 2.0, 3: 0.4},
    6: {6: 25.0, 5: 2.0, 4: 0.4},
}

VALID_SIZES = range(2, 7)


@dataclass(frozen=True)
class PayoutTable:
    power: dict[int, float]
    flex: dict[int, dict[int, float]]

    def multipliers(self, n_legs: int, entry_type: str) -> dict[int, float]:
        """Return {num_correct: return_multiple} for an entry.

        Power is expressed in the same {num_correct: mult} shape (only the
        all-correct key is nonzero) so the EV engine can treat both uniformly.
        """
        if entry_type == "power":
            m = self.power.get(n_legs)
            if m is None:
                raise ValueError(f"no power multiplier for {n_legs} legs")
            return {n_legs: m}
        if entry_type == "flex":
            m = self.flex.get(n_legs)
            if m is None:
                raise ValueError(f"no flex table for {n_legs} legs")
            return dict(m)
        raise ValueError(f"unknown entry_type: {entry_type}")

    def available_types(self, n_legs: int) -> list[str]:
        types = []
        if n_legs in self.power:
            types.append("power")
        if n_legs in self.flex:
            types.append("flex")
        return types


DEFAULT_PAYOUTS = PayoutTable(power=POWER_MULT, flex=FLEX_MULT)

# ---- Goblin-mixed entries (user-observed payouts) ----
# (n_legs, n_goblins) -> multiplier. 2-pick with one goblin pays 2x (vs 3x
# standard); 3-pick with one goblin pays 3.5x (vs 5x standard).
GOBLIN_MIX_MULT: dict[tuple[int, int], float] = {
    (2, 1): 2.0,
    (3, 1): 3.5,
}

# Implied goblin hit probability, inferred by holding PrizePicks' house edge
# constant across entry types:
#   2-pick: standard house keeps 25% (fair 4x, pays 3x). Equal-edge goblin
#           entry: joint = 0.75/2.0 = 0.375 = 0.5 * p_gob  ->  p_gob = 0.750
#   3-pick: standard house keeps 37.5% (fair 8x, pays 5x). One-goblin entry:
#           joint = 0.625/3.5 = 0.1786 = 0.25 * p_gob     ->  p_gob = 0.714
IMPLIED_GOBLIN_PROB_2PICK = 0.750
IMPLIED_GOBLIN_PROB_3PICK = 0.714
IMPLIED_GOBLIN_PROB = 0.732  # midpoint; used when entry size is not yet fixed


def entry_multiplier(n_legs: int, n_goblins: int) -> float | None:
    """Payout multiplier for an all-must-hit entry with n_goblins goblin legs."""
    if n_goblins == 0:
        return POWER_MULT.get(n_legs)
    return GOBLIN_MIX_MULT.get((n_legs, n_goblins))
