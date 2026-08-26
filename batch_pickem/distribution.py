"""Turn a game-by-game stat series into P(over/under a line).

Baseball per-game counts are typically overdispersed (variance > mean), so a
negative binomial is the natural model; we fall back to Poisson when the data
is not overdispersed or too sparse to estimate dispersion. Both are fit by
method of moments -- simple, robust, and adequate for the tail probabilities
that demon/goblin lines hinge on.

We also expose the empirical (histogram) probability as a cross-check; large
gaps between model and empirical flag a player whose distribution is changing
(injury, role change) and whose line deserves manual eyes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

MIN_GAMES = 10  # below this, estimates are too noisy to trust


@dataclass
class StatModel:
    kind: str          # "negbin" | "poisson"
    mean: float
    var: float
    n: int
    # params (poisson: lam; negbin: r, p)
    lam: float = 0.0
    r: float = 0.0
    p: float = 0.0

    def pmf(self, k: int) -> float:
        if k < 0:
            return 0.0
        if self.kind == "poisson":
            return math.exp(-self.lam + k * math.log(self.lam) - math.lgamma(k + 1)) if self.lam > 0 else (1.0 if k == 0 else 0.0)
        # negative binomial
        r, p = self.r, self.p
        log_pmf = (
            math.lgamma(k + r) - math.lgamma(r) - math.lgamma(k + 1)
            + r * math.log(p) + k * math.log(1.0 - p)
        )
        return math.exp(log_pmf)

    def cdf(self, k: int) -> float:
        """P(X <= k)."""
        if k < 0:
            return 0.0
        return sum(self.pmf(i) for i in range(0, k + 1))

    def prob_ge(self, k: int) -> float:
        """P(X >= k)."""
        return max(0.0, 1.0 - self.cdf(k - 1))

    def prob_over(self, line: float) -> float:
        """P(stat strictly beats the line). PrizePicks lines are .5, so over
        line=3.5 means X >= 4."""
        return self.prob_ge(math.ceil(line))

    def prob_under(self, line: float) -> float:
        return 1.0 - self.prob_over(line)


def fit(series: list[float]) -> StatModel | None:
    n = len(series)
    if n < MIN_GAMES:
        return None
    mean = sum(series) / n
    if mean <= 0:
        return None
    var = sum((x - mean) ** 2 for x in series) / (n - 1)

    # Overdispersed -> negative binomial (method of moments).
    if var > mean * 1.05:
        p = mean / var                     # in (0,1)
        r = mean * mean / (var - mean)     # > 0
        return StatModel("negbin", mean, var, n, r=r, p=p)
    # Otherwise Poisson.
    return StatModel("poisson", mean, var, n, lam=mean)


def fit_adjusted(series: list[float], adjusted_mean: float) -> StatModel | None:
    """Refit at a new mean, preserving the series' dispersion *shape*.

    Used by the playing-time adjustment: we keep the player's variance-to-mean
    ratio (how streaky the stat is) but shift the level to today's expected
    opportunities. Fixes the bias where a part-timer's season average
    understates his output on a day he actually starts.
    """
    n = len(series)
    if n < MIN_GAMES or adjusted_mean <= 0:
        return None
    mean = sum(series) / n
    if mean <= 0:
        return None
    var = sum((x - mean) ** 2 for x in series) / (n - 1)
    disp = var / mean  # variance-to-mean ratio (1.0 = Poisson-like)
    adj_var = disp * adjusted_mean
    if adj_var > adjusted_mean * 1.05:
        p = adjusted_mean / adj_var
        r = adjusted_mean * adjusted_mean / (adj_var - adjusted_mean)
        return StatModel("negbin", adjusted_mean, adj_var, n, r=r, p=p)
    return StatModel("poisson", adjusted_mean, adj_var, n, lam=adjusted_mean)


def adjusted_line_probability(
    stats: list[float], opportunities: list[float], expected_opp: float, line: float
) -> LineProb | None:
    """P(over/under) scaled to expected opportunities (PAs/batters faced).

    rate = total stat / total opportunities; adjusted mean = rate * expected_opp.
    """
    if len(stats) < MIN_GAMES:
        return None
    total_opp = sum(opportunities)
    if total_opp <= 0:
        return None
    rate = sum(stats) / total_opp
    adj_mean = rate * expected_opp
    model = fit_adjusted(stats, adj_mean)
    if model is None:
        return None
    po = model.prob_over(line)
    emp = empirical_prob_over(stats, line)
    return LineProb(
        prob_over=round(po, 4),
        prob_under=round(1.0 - po, 4),
        model_kind=model.kind,
        n_games=model.n,
        mean=round(adj_mean, 3),
        empirical_over=round(emp, 4),
        disagreement=round(abs(po - emp), 4),
    )


def empirical_prob_over(series: list[float], line: float) -> float:
    if not series:
        return 0.0
    return sum(1 for x in series if x > line) / len(series)


@dataclass
class LineProb:
    prob_over: float
    prob_under: float
    model_kind: str
    n_games: int
    mean: float
    empirical_over: float
    disagreement: float   # |model - empirical| for the over side


def line_probability(series: list[float], line: float) -> LineProb | None:
    model = fit(series)
    if model is None:
        return None
    po = model.prob_over(line)
    emp = empirical_prob_over(series, line)
    return LineProb(
        prob_over=round(po, 4),
        prob_under=round(1.0 - po, 4),
        model_kind=model.kind,
        n_games=model.n,
        mean=round(model.mean, 3),
        empirical_over=round(emp, 4),
        disagreement=round(abs(po - emp), 4),
    )


if __name__ == "__main__":
    # A low-variance series (var ~= mean) should fit Poisson and match the
    # closed form P(X>=1) = 1 - e^-mean.
    series = [1.0, 1.0, 1.0, 2.0, 0.0, 1.0, 1.0, 2.0, 0.0, 1.0, 1.0, 1.0]
    m = fit(series)
    assert m is not None
    # P(X>=1) for poisson(mean) = 1 - e^-mean
    if m.kind == "poisson":
        assert abs(m.prob_ge(1) - (1 - math.exp(-m.mean))) < 1e-9

    # Overdispersed series -> negbin, probabilities sum sanely
    over = [0.0, 0.0, 4.0, 0.0, 8.0, 0.0, 1.0, 5.0, 0.0, 2.0, 0.0, 4.0, 0.0, 8.0]
    mo = fit(over)
    assert mo is not None and mo.kind == "negbin"
    total = sum(mo.pmf(k) for k in range(0, 60))
    assert abs(total - 1.0) < 1e-3, total
    assert 0.0 <= mo.prob_over(3.5) <= 1.0

    lp = line_probability(over, 3.5)
    print("distribution self-tests passed")
    print(f"  overdispersed fit: {mo.kind} mean={mo.mean:.2f} var={mo.var:.2f}")
    print(f"  P(over 3.5)={lp.prob_over} empirical={lp.empirical_over} "
          f"disagreement={lp.disagreement}")
