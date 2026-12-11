"""Expected-value math for PrizePicks entries.

An entry is a set of legs, each with a probability the chosen side hits. We
need the distribution over "number of legs correct" to value Flex entries
(which pay on partial hits). Under independence that distribution is
Poisson-binomial; we compute it exactly with an O(n^2) DP.

Correlation: real legs are not independent (same-game overs move together).
`hit_distribution` accepts an optional pairwise-correlation adjustment, but the
default is independence. Estimating correlations needs historical data (a later
stage); until then EV is an independence approximation and same-game stacks are
merely *flagged*, not repriced.
"""

from __future__ import annotations

from dataclasses import dataclass

from batch_pickem.payouts import PayoutTable


def hit_distribution(probs: list[float]) -> list[float]:
    """Poisson-binomial pmf: dist[k] = P(exactly k of the legs hit).

    Returns a list of length len(probs)+1.
    """
    dist = [1.0]
    for p in probs:
        p = min(max(p, 0.0), 1.0)
        new = [0.0] * (len(dist) + 1)
        for k, dk in enumerate(dist):
            new[k] += dk * (1.0 - p)      # this leg misses
            new[k + 1] += dk * p          # this leg hits
        dist = new
    return dist


@dataclass
class EntryEV:
    entry_type: str
    n_legs: int
    return_multiple: float   # expected total return per unit stake
    ev: float                # net expected profit per unit stake (return - 1)
    win_prob: float          # P(entry pays anything > 0)
    all_hit_prob: float      # P(every leg hits)
    kelly: float             # full-Kelly stake fraction of bankroll
    hit_dist: list[float]


def entry_ev(
    probs: list[float],
    entry_type: str,
    payouts: PayoutTable,
) -> EntryEV:
    """Value an entry from its legs' hit probabilities."""
    n = len(probs)
    dist = hit_distribution(probs)
    mult = payouts.multipliers(n, entry_type)

    return_multiple = sum(dist[k] * mult.get(k, 0.0) for k in range(n + 1))
    win_prob = sum(dist[k] for k, m in mult.items() if m > 0)
    return EntryEV(
        entry_type=entry_type,
        n_legs=n,
        return_multiple=return_multiple,
        ev=return_multiple - 1.0,
        win_prob=win_prob,
        all_hit_prob=dist[n],
        kelly=kelly_fraction(dist, mult),
        hit_dist=dist,
    )


def kelly_fraction(hit_dist: list[float], mult: dict[int, float]) -> float:
    """Full-Kelly stake fraction that maximizes expected log growth.

    An entry is a bet with several possible payoff outcomes (partial Flex
    hits), so the simple two-outcome Kelly formula doesn't apply. We maximize
    g(f) = Σ_k P(k) * log(1 - f + f*mult[k]) over f in [0,1) by ternary search
    on the concave objective. Returns 0.0 if the bet is not +EV.
    """
    outcomes = [(hit_dist[k], mult.get(k, 0.0)) for k in range(len(hit_dist))]

    def growth(f: float) -> float:
        total = 0.0
        for p, m in outcomes:
            if p <= 0:
                continue
            wealth = 1.0 - f + f * m
            if wealth <= 0:
                return float("-inf")  # ruin on this outcome
            total += p * _log(wealth)
        return total

    lo, hi = 0.0, 0.999
    if growth(1e-6) <= growth(0.0):
        return 0.0  # not +EV -> stake nothing
    for _ in range(80):
        m1 = lo + (hi - lo) / 3
        m2 = hi - (hi - lo) / 3
        if growth(m1) < growth(m2):
            lo = m1
        else:
            hi = m2
    return round((lo + hi) / 2, 4)


def _log(x: float) -> float:
    import math

    return math.log(x)


def best_entry_type(probs: list[float], payouts: PayoutTable) -> EntryEV | None:
    """Higher-EV of power/flex for this exact leg set, or None if unsupported."""
    n = len(probs)
    best: EntryEV | None = None
    for etype in payouts.available_types(n):
        cand = entry_ev(probs, etype, payouts)
        if best is None or cand.ev > best.ev:
            best = cand
    return best


if __name__ == "__main__":
    from batch_pickem.payouts import DEFAULT_PAYOUTS as P

    # Two independent 60% legs, Power 2-leg @3.0x:
    #   P(both) = 0.36, return = 0.36*3 = 1.08, EV = +0.08
    e = entry_ev([0.6, 0.6], "power", P)
    assert abs(e.all_hit_prob - 0.36) < 1e-9
    assert abs(e.return_multiple - 1.08) < 1e-9
    assert abs(e.ev - 0.08) < 1e-9

    # hit_distribution sanity: three 50% legs -> [1,3,3,1]/8
    d = hit_distribution([0.5, 0.5, 0.5])
    assert [round(x, 3) for x in d] == [0.125, 0.375, 0.375, 0.125]

    # Flex 6-leg with all legs at 0.7: win_prob = P(>=4 correct)
    e6 = entry_ev([0.7] * 6, "flex", P)
    manual_win = sum(hit_distribution([0.7] * 6)[k] for k in (4, 5, 6))
    assert abs(e6.win_prob - manual_win) < 1e-9

    # best_entry_type picks the higher-EV structure
    bt = best_entry_type([0.58] * 5, P)
    assert bt is not None and bt.entry_type in ("power", "flex")

    # Kelly: a +EV bet stakes >0; a -EV bet stakes 0.
    assert e.kelly > 0.0, "profitable 2x60% power should have positive Kelly"
    neg = entry_ev([0.4, 0.4], "power", P)  # 0.16*3 = 0.48 return -> -EV
    assert neg.kelly == 0.0, "-EV entry must stake nothing"

    print("ev self-tests passed")
    print(f"  2x60% power: EV={e.ev:+.3f} return={e.return_multiple:.3f} kelly={e.kelly:.3f}")
    print(f"  6x70% flex:  EV={e6.ev:+.3f} win_prob={e6.win_prob:.3f} kelly={e6.kelly:.3f}")
    print(f"  5x58% best:  {bt.entry_type} EV={bt.ev:+.3f} kelly={bt.kelly:.3f}")
