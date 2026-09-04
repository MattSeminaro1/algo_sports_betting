"""What the graded archive actually says about the board.

    python -m run.measure
    python -m run.measure --min-n 200

This is the payoff for the identity/outcomes work: every board line ever
scraped, joined to what actually happened, with the lines priced after first
pitch excluded. It answers one question per tier -- does this tier hit at the
rate its payout implies? -- and says how confident the sample allows.

WHAT EACH TIER IS COMPARED AGAINST, AND WHY
-------------------------------------------
standard  50%. A standard line is meant to be a coin flip; the payout assumes
          it. Deviation IS the edge, and its direction says which side to take.

goblin    IMPLIED_GOBLIN_PROB (0.732), derived in payouts.py by holding
          PrizePicks' house edge constant across entry types. A goblin is a
          reduced line at a reduced payout, so the over is the goblin side and
          this is the rate it must clear to be worth taking.

demon     Nothing, deliberately. A demon's multiplier varies per projection and
          is NOT in the projections API -- `adjusted_odds` is only a boolean
          flag saying the line was moved, confirmed against the raw payloads.
          So the hit rate is reported descriptively and EV needs the multiplier
          read off a real slip. Inventing a constant here would produce a
          number that looks like the goblin one and means nothing.

THE OVER IS THE SIDE THAT MATTERS
---------------------------------
Both demon and goblin are lines PrizePicks moved so that OVER is the
interesting side. Standard is symmetric, so its over rate and under rate are
each other's complement (net of pushes) and either reads the same.

SAMPLE SIZE
-----------
Every rate carries n and a z against its null. A 6% deviation on 200 legs is
noise; the same deviation on 5,000 is a finding. Rows below --min-n are shown
but never flagged.
"""

from __future__ import annotations

import argparse
import collections
import math

from batch_pickem.payouts import IMPLIED_GOBLIN_PROB, entry_multiplier
from batch_pickem.pushes import outcome
from shared import outcomestore

NULLS = {"standard": 0.50, "goblin": IMPLIED_GOBLIN_PROB}


def _z(hits: int, n: int, p0: float) -> float:
    """Standard normal z for a proportion against a null. 0 when undefined."""
    if n <= 0 or not 0 < p0 < 1:
        return 0.0
    se = math.sqrt(p0 * (1.0 - p0) / n)
    return ((hits / n) - p0) / se if se else 0.0


def _tally(legs, key) -> dict:
    """{key: {'over': hits, 'push': n, 'n': n}} over graded legs."""
    out: dict = collections.defaultdict(
        lambda: {"over": 0, "push": 0, "n": 0})
    for leg in legs:
        k = key(leg)
        if k is None:
            continue
        r = outcome(leg["value"], leg["line"], "over")
        b = out[k]
        b["n"] += 1
        if r == "win":
            b["over"] += 1
        elif r == "push":
            b["push"] += 1
    return dict(out)


def _line(label: str, b: dict, p0: float | None, min_n: int,
          width: int = 26) -> str:
    n, hits = b["n"], b["over"]
    rate = hits / n if n else 0.0
    s = f"  {label:<{width}} {rate:6.1%} over  n={n:>6,}"
    if b["push"]:
        s += f"  ({b['push']} push)"
    if p0 is not None and n:
        z = _z(hits, n, p0)
        s += f"   z={z:+5.1f} vs {p0:.0%}"
        if n >= min_n and abs(z) >= 2.0:
            s += "  <<<"
    return s


def report(min_n: int = 200, top: int = 12) -> str:
    legs = outcomestore.graded_legs(limit=2_000_000)
    L: list[str] = []
    if not legs:
        return ("No graded legs yet.\n"
                "  Run:  python -m run.backfill      (history on disk)\n"
                "  then: python -m run.sync_games && python -m run.settle_outcomes")

    dates = {leg["commence_time"][:10] for leg in legs if leg["commence_time"]}
    players = {leg["player_id"] for leg in legs}
    L.append(f"GRADED ARCHIVE: {len(legs):,} legs | {len(dates)} slate dates "
             f"| {len(players):,} players")
    L.append(f"  {min(dates)} .. {max(dates)}" if dates else "")
    L.append("")

    by_tier = _tally(legs, lambda l: l["tier"] or "standard")
    L.append("== BY TIER ==")
    for tier, b in sorted(by_tier.items(), key=lambda kv: -kv[1]["n"]):
        L.append(_line(tier, b, NULLS.get(tier), min_n))
    if "demon" in by_tier:
        L.append("    demon has no null: its multiplier varies per projection "
                 "and is not in the feed")
    L.append("")

    for tier in ("standard", "goblin"):
        rows = [l for l in legs if (l["tier"] or "standard") == tier]
        if not rows:
            continue
        p0 = NULLS[tier]
        L.append(f"== {tier.upper()} BY STAT (null {p0:.0%}) ==")
        by_stat = _tally(rows, lambda l: l["stat"])
        ranked = sorted(by_stat.items(),
                        key=lambda kv: -abs(_z(kv[1]["over"], kv[1]["n"], p0)))
        for stat, b in ranked[:top]:
            L.append(_line(stat, b, p0, min_n))
        flagged = [s for s, b in ranked
                   if b["n"] >= min_n and abs(_z(b["over"], b["n"], p0)) >= 2.0]
        L.append(f"  {len(flagged)} stat(s) deviate at 2 sigma with n>={min_n}"
                 + (f": {', '.join(flagged[:6])}" if flagged else ""))
        L.append("")

    # The inversion: what would these rates have to pay to break even, versus
    # what PrizePicks actually pays. This is the only part that does not depend
    # on IMPLIED_GOBLIN_PROB being right -- it uses the MEASURED rates, so it
    # survives that constant being wrong.
    std = by_tier.get("standard")
    gob = by_tier.get("goblin")
    if std and std["n"]:
        p_std = std["over"] / std["n"]
        p_gob = (gob["over"] / gob["n"]) if gob and gob["n"] else None
        L.append("== WHAT THESE RATES ARE WORTH ==")
        L.append(f"  measured: standard {p_std:.1%}"
                 + (f", goblin {p_gob:.1%}" if p_gob else ""))
        L.append(f"  {'entry':<22} {'joint':>7} {'breakeven':>10} "
                 f"{'pays':>7} {'EV':>8}")
        for n_legs, n_gob in ((2, 0), (3, 0), (4, 0), (5, 0), (2, 1), (3, 1)):
            if n_gob and p_gob is None:
                continue
            mult = entry_multiplier(n_legs, n_gob)
            if not mult:
                continue
            joint = (p_std ** (n_legs - n_gob)) * ((p_gob or 1.0) ** n_gob)
            if joint <= 0:
                continue
            label = (f"{n_legs}-pick"
                     + (f" + {n_gob} goblin" if n_gob else " standard"))
            L.append(f"  {label:<22} {joint:7.4f} {1 / joint:9.2f}x "
                     f"{mult:6.1f}x {mult * joint - 1:+7.1%}")
        L.append("  Assumes independent legs. Correlation moves `joint`, which")
        L.append("  is what the entry builder exists to exploit -- but pooled")
        L.append("  lifts measured ~1.2x, nowhere near closing these gaps.")
        L.append("")

    L.append("== READING THIS ==")
    L.append("  '<<<' marks 2-sigma deviations with enough sample to mean it.")
    L.append("  A standard stat under 50% over means the UNDER is the side.")
    L.append("  A goblin rate below 73% means goblins are priced above what")
    L.append("  they deliver -- the payout does not cover the hit rate.")
    L.append("  None of this is EV yet: correlation and the entry multiplier")
    L.append("  decide that. It is the per-leg truth those are built on.")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--min-n", type=int, default=200,
                    help="minimum legs before a deviation is flagged")
    ap.add_argument("--top", type=int, default=12)
    a = ap.parse_args()
    print(report(min_n=a.min_n, top=a.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

