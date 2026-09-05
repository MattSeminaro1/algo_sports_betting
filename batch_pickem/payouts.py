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
# MEASURED from real entries captured off the account on 2026-08-26 (see
# data/pickem_capture). These are not published tables or app screenshots but
# the API's own `payouts` field on placed wagers:
#
#   wager 1749646963  2-pick  $20 -> $60   payouts {"2": {multiplier: 3}}
#   wager 1749645064  3-pick  $20 -> $120  payouts {"3": {multiplier: 6}}
#
# The 3-leg entry was 6.0x, not the 5.5x previously recorded here. The 5.5x
# observation (2026-07-08) came from an entry containing Olson + Albies, both
# Braves -- and the API exposes a `correlated_entry` flag, false on all three
# entries captured tonight. So 6.0x is the uncorrelated standard and 5.5x was
# most likely a same-team reduction. Stated as the most consistent reading of
# two observations, not as a verified rule: a same-team 3-pick should be
# re-checked against its displayed multiplier before being trusted at 6.0x.
#
# 1 is a real rung. It is not an entry you can place, but it is what a larger
# entry becomes after legs void, and it PAYS rather than refunding -- see
# VOID_LADDER.
POWER_MULT: dict[int, float] = {
    1: 1.5,
    2: 3.0,
    3: 6.0,
    4: 10.0,
    5: 20.0,
    6: 37.5,
}

# NOT USED BY ANYTHING. Kept only as a record, and labelled because a bare
# constant beside POWER_MULT reads as an active pricing rule.
#
# It came from a 3-pick containing a same-team pair displaying 5.5x on
# 2026-07-08, on the theory that PrizePicks reduces the multiplier for
# correlated legs. Two things have happened since:
#
#   - PrizePicks has an explicit `correlated_entry` flag and it is FALSE on
#     all 60 entries this account has placed, including the 5.5x ones. So
#     whatever moves the multiplier, that flag is not it.
#   - The quote turns out not to be a constant AT ALL: 3-picks priced at 6.00x
#     were quoted 3.25x to 6.20x, and two IDENTICALLY composed all-standard
#     3-picks came back 6.00x and 5.50x. No (size, composition) table can
#     produce both.
#
# The live version of this question is payoutaudit.reduction_evidence(), which
# reports the entries and their same-team pairs and calls itself evidence.
CORRELATED_3PICK_MULT = 5.5  # unreferenced; see payoutaudit.reduction_evidence

# ---- what an entry becomes when legs VOID (push or DNP) ----
# From `full_payout_multipliers` on the captured wagers. The outer index is the
# number of legs voided; the entry is paid at the rung for its surviving size:
#
#   3-pick: [[6.0], [3.0, 0.0, 0.0], [1.5, 0.0, 0.0]]
#   2-pick: [[3.0], [1.5, 0.0, 0.0]]
#
# Two things this settles, both of which the codebase had wrong:
#
#   1. A reduced entry pays the STANDARD rate for its new size -- a 3-pick with
#      one void pays 3.0x, exactly what a 2-pick pays. So the ladder is just
#      POWER_MULT[surviving legs] and needs no separate table.
#   2. Dropping below two legs is NOT a refund. A lone survivor pays 1.5x if it
#      wins and ZERO if it loses -- the stake stays at risk. That is strictly
#      worse than a refund on the downside and better on the upside, and it is
#      the opposite of what a "refund" assumption implies.
#
# Promotions break the clean halving: promo entry 1749648988 laddered 3.6 ->
# 1.65 rather than 3.6 -> 1.8. So when an entry's own multipliers are known,
# read them; this table is the fallback, not the authority.
def void_ladder(n_legs: int, n_voided: int) -> float:
    """Multiplier for an entry of `n_legs` after `n_voided` legs void."""
    remaining = n_legs - n_voided
    if remaining < 1:
        return 1.0            # everything voided: stake genuinely returned
    return POWER_MULT.get(remaining, 1.0)

# ---- FLEX: {num_legs: {num_correct: multiplier}} ----
# Any #correct not listed pays 0.
#
# REACHED BY NOTHING LIVE, and NEVER OBSERVED. Twelve numbers, none of them
# corroborated by a placed entry: all 60 entries in the account are
# game_mode='prizepools', so no flex entry has ever been quoted, let alone
# settled.
#
# The only consumer is PayoutTable.multipliers(n, "flex"), read by
# batch_pickem.ev.best_entry_type, read by batch_pickem.optimize -- which
# nothing imports and no scheduled task runs. It is an unbuilt stage that
# match.py's docstring calls "next stage".
#
# Labelled rather than deleted because the optimizer is a legitimate thing to
# build. But if it IS built, these twelve numbers become live prices with no
# evidence behind them -- the POWER_MULT[4,5,6] problem, worse, because power
# at least has two corroborated sizes to calibrate the published table's
# reliability against. tests/test_payout_reachability.py fails the moment
# optimize becomes reachable, so the question cannot be skipped by accident.
FLEX_MULT: dict[int, dict[int, float]] = {
    3: {3: 2.25, 2: 1.25},
    4: {4: 5.0, 3: 1.5},
    5: {5: 10.0, 4: 2.0, 3: 0.4},
    6: {6: 25.0, 5: 2.0, 4: 0.4},
}

# Unreferenced. The sizes actually offered are decided per caller -- the
# recommendations builder uses (2, 3) and the EV table (2, 3, 4, 5) -- so this
# never constrained anything.
VALID_SIZES = range(2, 7)  # unreferenced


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
