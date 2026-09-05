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
    """{key: {'over': hits, 'push': pushed, 'n': DECIDED legs}} per bucket.

    `n` counts legs that produced a decision. A push is neither a win nor a
    loss -- the leg voids and the entry re-prices one size down -- so leaving
    it in the denominator while it can never reach the numerator biases every
    rate downward by exactly the push rate, and drags the z against a 50% null
    negative with it.

    This is also the convention every other surface already uses: v_stat_edge,
    v_tier_sides and v_coverage_by_date all carry `is_push = 0`, and so does
    every query in shared/boardedge.py. Counted here rather than filtered so
    `push` can still be printed -- excluded from the arithmetic is not the
    same as hidden, and a bucket that pushed a third of the time is telling
    you something about the line.
    """
    out: dict = collections.defaultdict(
        lambda: {"over": 0, "push": 0, "n": 0})
    for leg in legs:
        k = key(leg)
        if k is None:
            continue
        r = outcome(leg["value"], leg["line"], "over")
        b = out[k]
        if r == "push":
            b["push"] += 1
            continue
        b["n"] += 1
        if r == "win":
            b["over"] += 1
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


CALIBRATION_BUCKETS = ((0.0, 0.35), (0.35, 0.45), (0.45, 0.55),
                       (0.55, 0.65), (0.65, 1.0))

# Distinct GAMES, not legs, before a calibration gap is treated as a finding.
# Nine hitters in one low-scoring game miss together; the legs are not
# independent trials, and a z computed as though they were invents confidence
# out of correlation. 30 games is roughly two slates.
MIN_GAMES_FOR_CALIBRATION = 30


def _book_section(min_n: int) -> list[str]:
    """Are the sportsbooks calibrated, and does PrizePicks disagree usefully?

    Everything downstream rests on the first question. The project's thesis is
    that a devigged book line is close to a true probability and a PrizePicks
    line that differs from it is an edge -- which is worth nothing if the books
    are not actually calibrated. This measures it instead of assuming it.
    """
    from shared import linestore

    rows = linestore.graded_lines()
    # A leg that landed exactly on the book's line produced no decision, and
    # the book's own probability is already conditional on one being reached --
    # a half-point line cannot push, which is why books post them. Comparing a
    # push-inclusive rate against that number understates the leg by exactly
    # the push probability, in the buckets and in the Brier score alike. See
    # pushes.LegProbs.conditional_win, which states the same thing from the
    # other direction.
    decided = [r for r in rows
               if outcome(r["value"], r["book_line"], "over") != "push"]
    n_pushed = len(rows) - len(decided)
    rows = decided
    L: list[str] = []
    if not rows:
        s = linestore.stats()
        L.append("== BOOK CALIBRATION ==")
        if not s["lines"]:
            L.append("  No closing lines stored yet. Run, before first pitch:")
            L.append("    python -m run.snapshot_lines")
        else:
            L.append(f"  {s['lines']:,} closing lines held, none yet joined to "
                     f"a settled outcome.")
            L.append("  Settle the slate: python -m run.settle_outcomes")
        L.append("")
        return L

    # GAMES, not legs, is the sample size that matters. Nine hitters in one
    # low-scoring game all miss together, so 112 legs off a single game is one
    # observation wearing a large n. Reporting a z on it was wrong in the
    # direction that manufactures findings, which is the direction that costs
    # money -- and this project already has a module devoted to that
    # correlation, so the report has no excuse for ignoring it.
    n_games = len({r["game_id"] for r in rows})
    L.append(f"== BOOK CALIBRATION ==  ({len(rows):,} closing lines across "
             f"{n_games} game(s))"
             + (f"  [{n_pushed:,} pushed, excluded]" if n_pushed else ""))
    trust = n_games >= MIN_GAMES_FOR_CALIBRATION
    if not trust:
        L.append(f"  ** {n_games} game(s) is not a sample. Legs within one game "
                 f"are correlated,")
        L.append(f"     so the effective n here is nearer {n_games} than "
                 f"{len(rows):,}. Shown, not judged;")
        L.append(f"     needs {MIN_GAMES_FOR_CALIBRATION}+ games. It fills in "
                 f"on its own once snapshot_lines runs daily. **")
    L.append(f"  {'book says':<14} {'actual':>8} {'n':>7}   {'gap':>7}")
    brier = 0.0
    for lo, hi in CALIBRATION_BUCKETS:
        bucket = [r for r in rows if lo <= r["fair_prob_over"] < hi]
        if not bucket:
            continue
        pred = sum(r["fair_prob_over"] for r in bucket) / len(bucket)
        hits = sum(1 for r in bucket
                   if outcome(r["value"], r["book_line"], "over") == "win")
        act = hits / len(bucket)
        flag = "  <<<" if (trust and len(bucket) >= min_n
                           and abs(_z(hits, len(bucket), pred)) >= 2.0) else ""
        L.append(f"  {lo:.2f}-{hi:.2f} ({pred:.0%})".ljust(16)
                 + f"{act:8.1%} {len(bucket):7,}   {act - pred:+7.1%}{flag}")
    for r in rows:
        won = outcome(r["value"], r["book_line"], "over") == "win"
        brier += (r["fair_prob_over"] - (1.0 if won else 0.0)) ** 2
    L.append(f"  Brier {brier / len(rows):.4f}  "
             f"(0.25 = always saying 50%; lower is better)")
    if trust:
        L.append("  Small, unsigned gaps across buckets mean the books are")
        L.append("  calibrated and their probability can be treated as truth.")
    L.append("")

    # The edge test, and the one that needs the OPPOSITE filter: where the book
    # priced a different line than PrizePicks, whose side did the result land on?
    disagree = [r for r in linestore.graded_lines(line_matched_only=False)
                if r["pp_line"] is not None and r["book_line"] is not None
                and abs(r["pp_line"] - r["book_line"]) > 1e-9]
    L.append(f"== PRIZEPICKS vs BOOK ==  ({len(disagree):,} lines differ of "
             f"{len(rows):,})")
    if disagree:
        # PrizePicks above the book's line makes the UNDER the value side, and
        # vice versa. Grade the side the disagreement points at.
        #
        # Graded against the PP line here, not the book's, so the push filter
        # has to be recomputed: these are precisely the rows where the two
        # lines differ, and a whole-number PP line is the case that pushes.
        hits = decided_n = pushed_n = 0
        for r in disagree:
            side = "under" if r["pp_line"] > r["book_line"] else "over"
            res = outcome(r["value"], r["pp_line"], side)
            if res == "push":
                pushed_n += 1
                continue
            decided_n += 1
            if res == "win":
                hits += 1
        rate = (hits / decided_n) if decided_n else 0.0
        dg = len({r["game_id"] for r in disagree})
        L.append(f"  taking the side the book implies: {rate:.1%} "
                 f"(n={decided_n:,} decided legs across {dg} game(s))"
                 + (f", {pushed_n:,} pushed" if pushed_n else ""))
        L.append("  Note this is a per-leg rate, not EV: most of these are")
        L.append("  demon/goblin rungs whose multiplier is not in the feed.")
    else:
        L.append("  No line disagreements in the sample yet.")
    L.append("")
    return L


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

    L.extend(_book_section(min_n))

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



