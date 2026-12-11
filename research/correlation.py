"""Measure same-game correlation between teammates' stat outcomes.

The PrizePicks structural edge (if it exists) is that fixed multipliers ignore
correlation: stacking positively-correlated same-team legs can beat a
multiplier's breakeven even when each leg is a fair coin flip. This module
answers the empirical question -- ARE they correlated enough to matter?

For each pair of same-team hitters we align their season game logs by date and
measure, at a given line:
  * Pearson correlation of the raw per-game values
  * empirical P(both over)  vs  P(A over) * P(B over)  [independence]
  * the lift = empirical_joint / independent_product

Aggregated across many pairs, the mean lift says whether same-team over-stacks
hit together more often than independence assumes -- and by how much, which we
turn into an EV verdict against the 2-leg Power multiplier.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from batch_pickem.lineups import fetch_lineups
from batch_pickem.mlb_stats import MLBStats
from batch_pickem.payouts import DEFAULT_PAYOUTS

MIN_SHARED_GAMES = 25


def align_by_date(a: list[tuple[str, float]], b: list[tuple[str, float]]):
    """Paired values for games both players appear in (matched on date)."""
    bd = dict(b)  # date -> value (doubleheaders collapse; rare, acceptable)
    av, bv = [], []
    for d, va in a:
        if d in bd:
            av.append(va)
            bv.append(bd[d])
    return av, bv


def pearson(x: list[float], y: list[float]) -> float | None:
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sxy = sum((x[i] - mx) * (y[i] - my) for i in range(n))
    sxx = sum((v - mx) ** 2 for v in x)
    syy = sum((v - my) ** 2 for v in y)
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / (sxx * syy) ** 0.5


@dataclass
class PairResult:
    a: str
    b: str
    n: int
    p_a: float
    p_b: float
    joint: float
    independent: float
    lift: float | None
    corr: float | None


def analyze_pair(av: list[float], bv: list[float], line: float) -> PairResult | None:
    n = len(av)
    if n < MIN_SHARED_GAMES:
        return None
    p_a = sum(1 for v in av if v > line) / n
    p_b = sum(1 for v in bv if v > line) / n
    joint = sum(1 for i in range(n) if av[i] > line and bv[i] > line) / n
    indep = p_a * p_b
    lift = joint / indep if indep > 0 else None
    return PairResult("", "", n, p_a, p_b, joint, indep, lift, pearson(av, bv))


def measure(stat: str = "Total Bases", line: float = 1.5, date: str | None = None):
    api = MLBStats()
    lu = fetch_lineups(date)
    # group confirmed hitters by team
    by_team: dict[str, list[str]] = {}
    # lineups exposes hitters as name_key -> StarterInfo; we need display names,
    # so pull them from the board instead via the directory reverse lookup.
    # Simpler: use the board's player_team. Fall back to lineup name_keys.
    import json
    from pathlib import Path
    board = Path(__file__).resolve().parent.parent / "data" / "board_latest.jsonl"
    seen = set()
    with board.open(encoding="utf-8") as f:
        for l in f:
            r = json.loads(l)
            if r.get("league") != "MLB":
                continue
            name = r.get("player_display_name")
            team = r.get("player_team")
            if not name or not team or name in seen:
                continue
            if lu.hitter(name):  # confirmed starter today
                by_team.setdefault(team, []).append(name)
                seen.add(name)

    # cache each player's dated series once
    series: dict[str, list[tuple[str, float]]] = {}
    def get(name: str):
        if name not in series:
            series[name] = api.dated_stat_series(name, stat) or []
        return series[name]

    results: list[PairResult] = []
    for team, players in by_team.items():
        for i in range(len(players)):
            for j in range(i + 1, len(players)):
                a, b = players[i], players[j]
                av, bv = align_by_date(get(a), get(b))
                res = analyze_pair(av, bv, line)
                if res:
                    res.a, res.b = a, b
                    results.append(res)
    return results


def verdict(results: list[PairResult], line: float, stat: str):
    corrs = [r.corr for r in results if r.corr is not None]
    lifts = [r.lift for r in results if r.lift is not None]
    mult2 = DEFAULT_PAYOUTS.power[2]  # 2-leg power multiplier
    breakeven = 1.0 / mult2

    # EV of a same-team 2-leg over-stack, correlated vs assuming independence
    ev_corr = [r.joint * mult2 - 1 for r in results]
    ev_indep = [r.independent * mult2 - 1 for r in results]
    n_pos_corr = sum(1 for e in ev_corr if e > 0)
    n_pos_indep = sum(1 for e in ev_indep if e > 0)

    print(f"\n=== {stat} over {line}: {len(results)} same-team hitter pairs ===")
    print(f"mean Pearson correlation: {statistics.mean(corrs):+.3f}" if corrs else "no corr")
    print(f"median correlation:       {statistics.median(corrs):+.3f}" if corrs else "")
    print(f"mean joint-hit lift (vs independence): {statistics.mean(lifts):.3f}x" if lifts else "")
    print(f"\n2-leg Power pays {mult2}x -> breakeven joint prob = {breakeven:.3f}")
    print(f"mean EV assuming independence: {statistics.mean(ev_indep):+.1%}")
    print(f"mean EV using measured joint:  {statistics.mean(ev_corr):+.1%}")
    print(f"pairs +EV under independence: {n_pos_indep}/{len(results)}")
    print(f"pairs +EV with correlation:   {n_pos_corr}/{len(results)}")

    print("\nTop 8 pairs by correlation:")
    for r in sorted(results, key=lambda x: (x.corr or -1), reverse=True)[:8]:
        print(f"  {r.a[:16]:<16} + {r.b[:16]:<16} n={r.n:>3} "
              f"corr={r.corr:+.2f} joint={r.joint:.2f} indep={r.independent:.2f} "
              f"lift={r.lift:.2f}x" if r.lift else "")


def run(stat: str = "Total Bases", line: float = 1.5, date: str | None = None):
    results = measure(stat, line, date)
    if not results:
        print("No pairs with enough shared games.")
        return
    verdict(results, line, stat)


if __name__ == "__main__":
    run(date="2026-07-07")
