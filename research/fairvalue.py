"""Reference probability: what a two-way market is actually worth.

Every venue this project touches -- PrizePicks lines, Kalshi contracts, DKeX
prices -- gets judged against a number produced here. It is deliberately the
only place that decides what "fair" means.

WHY EXCLUDE A BOOK FROM ITS OWN REFERENCE
-----------------------------------------
DKeX's prices are DraftKings' own pricing model, served as contracts: measured
2026-08-26, DKeX moneylines tracked DraftKings' sportsbook to a median of 1.1c.
So including `draftkings` in the consensus you compare DKeX against means
partly comparing DK to itself, which shrinks every gap toward zero and hides
the signal. The edge is precisely when DK disagrees with the rest of the market,
so the rest of the market has to be measured without them.

DISAGREEMENT IS A CONFIDENCE MEASURE
------------------------------------
A consensus of eight books that agree within 0.5c is a very different object
from eight books spread across 6c, even when the medians match. `dispersion`
carries that, and a caller acting on a 2c edge should refuse it when the books
themselves disagree by more than the edge.

DECIMAL ODDS, NOT AMERICAN
--------------------------
ParlayAPI quotes decimal. shared/devig.py takes AMERICAN, and feeding it 2.08
makes it read "+2.08" and return 98% -- which silently collapses every game to
a fake 50/50. That bug cost two wrong conclusions before it was spotted, so the
decimal path lives here explicitly rather than borrowing the American one.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

# Books excluded from a consensus used to judge DraftKings venues (DKeX,
# Pick6). Same firm, same model -- see the module docstring.
DRAFTKINGS_FAMILY = frozenset({"draftkings", "pick6"})

# Flat-payout DFS operators. Their "odds" are a fixed multiplier, not a priced
# opinion, so they carry no information about probability and must never enter
# a consensus.
DFS_FLAT_PAYOUT = frozenset({"prizepicks", "underdog", "sleeper", "betr",
                             "parlayplay", "fliff", "pick6"})

# Sharpest books: low margin, high limits, and the ones other books copy.
# Tracked separately because agreement with them is more meaningful than
# agreement with the median of everyone.
SHARP = frozenset({"pinnacle", "bet365", "novig"})


def devig_decimal(dec_a: float, dec_b: float) -> tuple[float, float, float]:
    """Two decimal prices -> (prob_a, prob_b, overround).

    Multiplicative (proportional) normalisation: each side keeps its share of
    the total implied probability. The overround is the book's margin, and on a
    no-vig venue it is the round-trip spread instead.

    WHAT THE CHOICE COSTS, MEASURED
    Multiplicative is one of several defensible methods and they disagree most
    on longshots. Across the 22,202 two-sided quotes in the archive, swapping
    it for the power method moves the fair probability by (median, in
    probability points):

        p ~ 0.5   0.0029     <- standard tier sits here
        p ~ 0.4   0.0112
        p ~ 0.3   0.0238
        p ~ 0.2   0.0309
        p ~ 0.1   0.0322     <- demons sit here

    So the method barely matters where the engine actually bets, and shifts a
    10% line by nearly a third of its own value. That is an independent reason
    for the standard-tier restriction -- one that has nothing to do with hit
    rates or payouts -- and a warning label on any future attempt to price
    demons off book quotes.

    Re-measurable as the archive grows: see method_sensitivity().
    """
    if dec_a <= 1.0 or dec_b <= 1.0:
        raise ValueError(f"decimal odds must exceed 1.0, got {dec_a}, {dec_b}")
    ra, rb = 1.0 / dec_a, 1.0 / dec_b
    total = ra + rb
    return ra / total, rb / total, total - 1.0


def devig_power(dec_a: float, dec_b: float, iters: int = 60) -> float:
    """The same two prices under the power method, for comparison only.

    p_i proportional to r_i**k, with k solved so the pair sums to 1. Removes
    proportionally more vig from longshots, which is the standard objection to
    multiplicative normalisation.

    NOT used for pricing. It exists so method_sensitivity() can say what the
    choice costs instead of the choice being invisible.
    """
    if dec_a <= 1.0 or dec_b <= 1.0:
        raise ValueError(f"decimal odds must exceed 1.0, got {dec_a}, {dec_b}")
    ra, rb = 1.0 / dec_a, 1.0 / dec_b
    lo, hi = 0.5, 3.0
    for _ in range(iters):
        k = (lo + hi) / 2.0
        if ra ** k + rb ** k > 1.0:
            lo = k
        else:
            hi = k
    return ra ** ((lo + hi) / 2.0)


def method_sensitivity(quotes) -> list[dict]:
    """How far the fair probability moves if the devig method changes.

    `quotes` is an iterable of (decimal_a, decimal_b). Bucketed by the
    multiplicative probability, because the disagreement is a function of how
    far the line sits from even money -- that is the whole shape of the
    finding, and a single pooled number would hide it.
    """
    buckets: dict[float, list[float]] = {}
    for dec_a, dec_b in quotes:
        try:
            pm, _pb, over = devig_decimal(dec_a, dec_b)
            pp = devig_power(dec_a, dec_b)
        except (ValueError, ZeroDivisionError):
            continue
        if not (0.0 < over < 0.5):
            continue
        buckets.setdefault(round(pm * 10) / 10, []).append(abs(pm - pp))
    return [{"band": b, "n": len(v),
             "median_shift": statistics.median(v)}
            for b, v in sorted(buckets.items()) if v]


def _mad(xs: list[float], med: float) -> float:
    """Median absolute deviation -- a spread measure a single wild quote
    cannot move, unlike max-min."""
    return statistics.median([abs(x - med) for x in xs]) if xs else 0.0


def reject_outliers(probs: list[float], books: list[str],
                    tolerance: float = 0.06) -> tuple[list[float], list[str], list[str]]:
    """Drop quotes that disagree with the median beyond `tolerance`.

    Live data on 2026-08-26 had BetMGM quoting Arizona at decimal 7.25 (~13%)
    while nine other books said ~50%, giving a 37-cent max-min spread on a
    market everyone actually agreed about. Whether that is a stale line or a
    mis-tagged market does not matter -- it is not an opinion about this game,
    and it must not reach a confidence measure.

    The median itself is already robust; this exists so `dispersion` reports
    genuine disagreement rather than one broken feed.
    """
    if len(probs) < 3:
        return probs, books, []
    med = statistics.median(probs)
    keep_p, keep_b, dropped = [], [], []
    for p, b in zip(probs, books):
        if abs(p - med) <= tolerance:
            keep_p.append(p)
            keep_b.append(b)
        else:
            dropped.append(b)
    # Never let rejection empty the set -- if most books are "outliers" the
    # median was the anomaly, and the caller should see the raw disagreement.
    if len(keep_p) < 2:
        return probs, books, []
    return keep_p, keep_b, dropped


@dataclass
class FairValue:
    """A consensus probability for ONE side of a two-way market."""

    prob: float
    n_books: int
    books: list[str] = field(default_factory=list)
    dispersion: float = 0.0        # robust spread (2x MAD) across books
    sharp_prob: float | None = None    # median of SHARP books alone
    overrounds: list[float] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    outliers: list[str] = field(default_factory=list)

    @property
    def trustworthy(self) -> bool:
        """Enough independent opinions, and they broadly agree.

        Two books are not a consensus; and books scattered across 4c are
        telling you nobody knows, which is not a number to trade a 2c edge
        against.
        """
        return self.n_books >= 3 and self.dispersion <= 0.04

    def disagreement_with(self, price: float) -> float:
        """Signed gap in probability points. Positive = price is CHEAP."""
        return self.prob - price

    def __str__(self) -> str:
        s = f"{self.prob * 100:.2f}% from {self.n_books} books (±{self.dispersion * 100:.1f}c)"
        if self.sharp_prob is not None:
            s += f", sharp {self.sharp_prob * 100:.2f}%"
        if self.outliers:
            s += f", dropped {','.join(self.outliers)}"
        return s


def consensus(quotes: dict[str, tuple[float, float]],
              exclude: frozenset[str] | set[str] = DRAFTKINGS_FAMILY,
              drop_dfs: bool = True) -> FairValue | None:
    """Median devigged probability of side A across books.

    quotes: {book_key: (decimal_a, decimal_b)} -- both sides required, because
            a one-sided quote cannot be devigged, only guessed at.

    Returns None when nothing usable survives filtering, rather than a
    zero-confidence number that a caller might act on by accident.
    """
    excl = set(exclude) | (set(DFS_FLAT_PAYOUT) if drop_dfs else set())
    probs, used, overs, excluded = [], [], [], []

    for book, pair in quotes.items():
        if book in excl:
            excluded.append(book)
            continue
        try:
            pa, _pb, over = devig_decimal(float(pair[0]), float(pair[1]))
        except (ValueError, TypeError, IndexError):
            continue
        # A wildly lopsided overround means a stale or mispulled quote, not a
        # real opinion; 20% would swamp the median it is meant to inform.
        if over < -0.01 or over > 0.20:
            continue
        probs.append(pa)
        used.append(book)
        overs.append(over)

    if not probs:
        return None

    probs, used, outliers = reject_outliers(probs, used)
    med = statistics.median(probs)
    sharp = [p for p, b in zip(probs, used) if b in SHARP]
    return FairValue(
        prob=med,
        n_books=len(set(used)),          # DISTINCT books; duplicates inflate trust
        books=sorted(set(used)),
        # 2x MAD, not max-min: one broken feed should not make nine agreeing
        # books look like chaos.
        dispersion=2.0 * _mad(probs, med),
        sharp_prob=statistics.median(sharp) if sharp else None,
        overrounds=overs,
        excluded=sorted(set(excluded)),
        outliers=sorted(set(outliers)),
    )


def edge_after_costs(price: float, fair: float, fee: float = 0.02,
                     half_spread: float = 0.005) -> float:
    """Net edge in probability points from BUYING at `price`.

    Costs are subtracted, not compared afterwards: a 2c gross gap against a 2c
    fee is not a small win, it is break-even, and every venue so far has had
    friction on the same order as the edge itself.
    """
    return (fair - price) - fee - half_spread


# A liquid MLB moneyline does not get mispriced by this much. A gap this size
# means one side of the comparison is broken -- a stale quote, a mis-tagged
# market, or our own join going wrong -- and the bigger it is, the MORE certain
# that becomes. Treating it as the day's best opportunity is exactly backwards.
IMPLAUSIBLE_GAP = 0.15


@dataclass
class Assessment:
    """A verdict on one price against one reference."""

    verdict: str            # "TRADE" | "NO_EDGE" | "UNTRUSTED_REFERENCE" | "SUSPECT_DATA"
    gross: float            # fair - price, probability points
    net: float              # after fees and half-spread
    fair: float
    price: float
    reason: str = ""

    @property
    def actionable(self) -> bool:
        return self.verdict == "TRADE"

    def __str__(self) -> str:
        return (f"{self.verdict}: price {self.price * 100:.2f}% vs fair "
                f"{self.fair * 100:.2f}%  gross {self.gross * 100:+.2f}c "
                f"net {self.net * 100:+.2f}c"
                + (f"  ({self.reason})" if self.reason else ""))


def assess(price: float, fv: FairValue, fee: float = 0.02,
           half_spread: float = 0.005, min_edge: float = 0.0) -> Assessment:
    """Should we act on `price` given reference `fv`?

    Order matters. Data sanity is checked BEFORE profitability, because the
    most profitable-looking rows are the ones most likely to be broken -- an
    ordering that only matters when it is wrong, and then it matters a lot.
    """
    gross = fv.prob - price
    net = edge_after_costs(price, fv.prob, fee, half_spread)

    if abs(gross) > IMPLAUSIBLE_GAP:
        return Assessment("SUSPECT_DATA", gross, net, fv.prob, price,
                          f"{abs(gross) * 100:.0f}c gap exceeds the "
                          f"{IMPLAUSIBLE_GAP * 100:.0f}c plausibility limit")
    if not fv.trustworthy:
        return Assessment("UNTRUSTED_REFERENCE", gross, net, fv.prob, price,
                          f"{fv.n_books} books, dispersion "
                          f"{fv.dispersion * 100:.1f}c")
    if net <= min_edge:
        return Assessment("NO_EDGE", gross, net, fv.prob, price)
    return Assessment("TRADE", gross, net, fv.prob, price)


if __name__ == "__main__":
    # Real DraftKings sportsbook quote, Cubs @ Diamondbacks, 2026-08-26.
    pa, pb, over = devig_decimal(1.971, 1.962)
    assert abs(pa + pb - 1.0) < 1e-12
    assert abs(over - 0.0171) < 0.001, over
    assert abs(pa - 0.4989) < 0.001, pa

    # The bug this module exists to avoid: American devig on decimal input.
    from shared.devig import devig_two_way
    wrong = devig_two_way(1.971, 1.962)
    assert abs(wrong.prob_over - 0.5) < 0.01, "american path collapses to ~50/50"
    assert abs(wrong.prob_over - pa) < 0.01, "…which happens to look plausible here"

    # A lopsided game separates them properly.
    pa2, _, _ = devig_decimal(2.08, 1.769)      # ATL / LAD
    assert abs(pa2 - 0.4596) < 0.002, pa2
    bad = devig_two_way(2.08, 1.769)
    assert abs(bad.prob_over - 0.4596) > 0.03, "american path is visibly wrong here"

    # --- consensus ---
    q = {
        "draftkings": (1.971, 1.962),     # excluded: same firm as DKeX
        "pinnacle":   (1.935, 1.971),
        "bet365":     (1.98, 1.926),
        "fanduel":    (1.926, 1.926),
        "fanatics":   (1.952, 1.87),
        "prizepicks": (2.0, 2.0),         # excluded: flat payout, no opinion
    }
    fv = consensus(q)
    assert fv is not None
    assert "draftkings" in fv.excluded and "prizepicks" in fv.excluded
    assert fv.n_books == 4, (fv.n_books, fv.books)
    assert fv.sharp_prob is not None, "pinnacle + bet365 should form a sharp set"
    assert fv.trustworthy, (fv.n_books, fv.dispersion)

    # DKeX quoted this game at 51.0%. Is that tradeable?
    net = edge_after_costs(0.51, fv.prob)
    print("fairvalue self-tests passed")
    print(f"  consensus (ex-DK): {fv}")
    print(f"  excluded         : {fv.excluded}")
    print(f"  DKeX 51.00%  ->  gross {(fv.prob - 0.51) * 100:+.2f}c, "
          f"net after costs {net * 100:+.2f}c  "
          f"({'TRADE' if net > 0 else 'no trade'})")

    # Guards
    assert consensus({"draftkings": (2.0, 2.0)}) is None, "all-excluded -> None"
    thin = consensus({"pinnacle": (1.9, 2.1), "bet365": (1.5, 2.6)})
    assert thin is not None and not thin.trustworthy, "2 books / wide spread is not trustworthy"

    # Outlier rejection, from the live 2026-08-26 Cubs/Diamondbacks case:
    # nine books near 50%, BetMGM at decimal 7.25 (~13%).
    wild = {
        "pinnacle": (1.935, 1.971), "bet365": (1.98, 1.926),
        "fanduel": (1.926, 1.926), "fanatics": (1.952, 1.87),
        "parx": (1.935, 1.877), "bovada": (1.909, 1.909),
        "betrivers": (1.962, 1.909), "novig": (1.98, 2.0),
        "betmgm": (7.25, 1.091),            # <- the broken quote
    }
    fw = consensus(wild)
    assert "betmgm" in fw.outliers, fw.outliers
    assert fw.dispersion < 0.04, f"one wild quote must not wreck dispersion: {fw.dispersion}"
    assert fw.trustworthy, "eight agreeing books should still be trustworthy"
    assert abs(fw.prob - 0.505) < 0.02, fw.prob
    print(f"  outlier case     : {fw}")

    # If MOST books disagree, the median was the anomaly -- keep everything and
    # let the caller see the mess rather than silently manufacturing agreement.
    split = consensus({"a": (1.2, 6.0), "b": (1.21, 5.9), "c": (5.0, 1.25),
                       "d": (4.9, 1.26)})
    assert split is not None and not split.outliers, split.outliers
    assert not split.trustworthy, "a genuinely split market is not trustworthy"

    # --- assess(): data sanity BEFORE profitability ---
    good = consensus(wild)                       # 8 agreeing books, ~50.5%
    assert assess(0.505, good).verdict == "NO_EDGE"
    assert assess(0.46, good).verdict == "TRADE", assess(0.46, good)

    # The 2026-08-26 Cleveland/Angels case: a 34c gap reported as the day's
    # best trade. It must be rejected as data, not ranked as opportunity.
    suspect = assess(0.9136, good)
    assert suspect.verdict == "SUSPECT_DATA", suspect
    assert not suspect.actionable
    print(f"  implausible gap  : {suspect}")

    # A big gap against an UNTRUSTED reference is still suspect data first --
    # ordering matters, and the wrong order only shows up when it is wrong.
    assert assess(0.95, split).verdict == "SUSPECT_DATA"
    assert assess(0.42, split).verdict == "UNTRUSTED_REFERENCE"
