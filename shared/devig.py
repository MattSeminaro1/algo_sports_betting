"""Odds math: American odds <-> probability, and vig removal.

A sportsbook's two-way price (Over/Under) has an overround -- the two implied
probabilities sum to >1, and the excess is the book's margin (vig). Removing it
recovers the book's estimate of the true probability, which is the sharp signal
we compare PrizePicks against.

All functions are pure so they can be unit-tested without any network.
"""

from __future__ import annotations

from dataclasses import dataclass


def american_to_prob(american: float) -> float:
    """Implied probability (incl. vig) of an American-odds price."""
    if american == 0:
        raise ValueError("American odds cannot be 0")
    if american > 0:
        return 100.0 / (american + 100.0)
    return -american / (-american + 100.0)


def american_to_decimal(american: float) -> float:
    if american > 0:
        return 1.0 + american / 100.0
    return 1.0 + 100.0 / -american


@dataclass
class DevigResult:
    prob_over: float
    prob_under: float
    overround: float  # sum of raw implied probs - 1 (the book's margin)
    method: str

    @property
    def fair_prob_over(self) -> float:
        return self.prob_over


def devig_two_way(
    over_american: float, under_american: float, method: str = "multiplicative"
) -> DevigResult:
    """Remove vig from a two-outcome market.

    method:
      "multiplicative" -- proportional normalization (industry default; each
                          side keeps its share of the total implied prob).
      "additive"       -- subtract half the overround from each side.
      "power"          -- solve for exponent k so probs^k sum to 1 (accounts
                          for favorite-longshot bias; best for lopsided lines).
    """
    raw_over = american_to_prob(over_american)
    raw_under = american_to_prob(under_american)
    overround = raw_over + raw_under - 1.0

    if method == "multiplicative":
        total = raw_over + raw_under
        p_over, p_under = raw_over / total, raw_under / total
    elif method == "additive":
        half = overround / 2.0
        p_over, p_under = raw_over - half, raw_under - half
    elif method == "power":
        p_over, p_under = _power_devig(raw_over, raw_under)
    else:
        raise ValueError(f"unknown devig method: {method}")

    return DevigResult(p_over, p_under, overround, method)


def _power_devig(raw_over: float, raw_under: float) -> tuple[float, float]:
    """Find k such that raw_over**k + raw_under**k == 1 (bisection)."""
    lo, hi = 0.5, 3.0
    for _ in range(60):
        k = (lo + hi) / 2.0
        s = raw_over**k + raw_under**k
        if s > 1.0:
            lo = k  # need larger exponent to shrink the sum
        else:
            hi = k
    k = (lo + hi) / 2.0
    p_over = raw_over**k
    p_under = raw_under**k
    total = p_over + p_under  # tiny residual; normalize it away
    return p_over / total, p_under / total


def no_vig_fair_odds(over_american: float, under_american: float,
                     method: str = "multiplicative") -> tuple[float, float]:
    """Return fair (no-vig) decimal odds for (over, under)."""
    r = devig_two_way(over_american, under_american, method)
    return 1.0 / r.prob_over, 1.0 / r.prob_under


if __name__ == "__main__":
    # Sanity checks against hand-computable values.
    assert abs(american_to_prob(100) - 0.5) < 1e-9
    assert abs(american_to_prob(-110) - 0.5238) < 1e-3
    assert abs(american_to_prob(150) - 0.4) < 1e-9

    # Standard -110/-110 market: fair prob should be 0.50 each, ~4.5% vig.
    r = devig_two_way(-110, -110)
    assert abs(r.prob_over - 0.5) < 1e-9
    assert abs(r.overround - 0.0476) < 1e-3

    # Lopsided market stays a valid distribution.
    r2 = devig_two_way(-300, 240, method="multiplicative")
    assert abs(r2.prob_over + r2.prob_under - 1.0) < 1e-9
    r3 = devig_two_way(-300, 240, method="power")
    assert abs(r3.prob_over + r3.prob_under - 1.0) < 1e-9

    print("devig self-tests passed")
    print(f"  -110/-110 -> over={r.prob_over:.4f} vig={r.overround:.4f}")
    print(f"  -300/+240 multiplicative -> over={r2.prob_over:.4f}")
    print(f"  -300/+240 power          -> over={r3.prob_over:.4f}")
