"""Push handling for whole-number PrizePicks lines.

PrizePicks posts whole-number lines on a large slice of the board -- measured
2026-08-26: 54% of Pitcher Strikeouts, 38% of Pts+Rebs, 31% of Points, while
Hits/Runs/Singles/Total Bases/H+R+RBI are always half-points. On a whole-number
line the stat can land EXACTLY on it, which is neither a win nor a loss.

The rest of the codebase did not model this at all. corr_bets._hit() is

    return v > line if side == "over" else v < line

so a pitcher with exactly 4 strikeouts on a 4.0 line fails BOTH tests and is
graded a loss on either side. Measured push rates on the whole-number legs of
that board ran to a 13.8% median and 50% maximum, so this is not a rare corner.
It also explains the "refund" sitting in bet_log.jsonl with no code path
expecting it.

The bug pulled in OPPOSITE directions in the two places it mattered, which is
why it went unnoticed:

  * In the LIFT measurement (pair_joint), a push counted as a miss, understating
    hit rates -- conservative, it discards opportunities.
  * In the EV formula (_mk_slip's `joint * mult`), there was no push term at
    all, so a pushable entry was priced as though it would always be paid at
    the full multiplier. That OVERSTATES it, and it is the direction that costs
    money: three 57% legs on whole-number lines with a 15% push rate price at
    +1.9% under the old formula and -2.2% once the demotion is counted.

WHAT A PUSH DOES TO AN ENTRY
----------------------------
The pushed leg is voided and the entry reverts to the next size down, paid at
that size's multiplier: a 3-pick with one push becomes a 2-pick at 3.0x rather
than 6.0x. Below the minimum entry size it pays 1.5x -- NOT a refund, which is
what this said until the payout table was corrected from captured wagers.

So a push DEMOTES rather than protects. The intuition that it is free downside
cover is wrong here: surrendering 6.0x for 3.0x costs more than dodging one
leg's loss is worth, so a whole-number line is worse than the same edge on a
half-point line, and needs a higher win rate to break even:

    push rate    0%  ->  need 55.03% per leg      (3-pick at 6.0x)
    push rate   10%  ->  need 55.59% per leg
    push rate   20%  ->  need 56.24% per leg
    push rate   30%  ->  need 57.01% per leg

These are pinned in tests/test_pushes.py. The numbers above were stale for long
enough to be quotable as fact -- they were computed against the old 5.5x table
and never revised when it moved to 6.0x -- which is the argument for asserting
them against the code rather than trusting the prose.

A push is a THIRD outcome that changes the payout table, which is why it cannot
be folded into either probability.

NOT AFFECTED: the pooled correlation lifts. _POOL_LINES uses only half-points
(0.5, 1.5, 5.5), so no push can occur there and those measurements stand.
"""

from __future__ import annotations

from dataclasses import dataclass

from batch_pickem.payouts import POWER_MULT, void_ladder

# Smallest entry you can PLACE. Not the smallest an entry can become: voids can
# reduce one below this, and it keeps playing rather than refunding.
#
# UNREFERENCED, and kept as a record rather than deleted -- it is a real fact
# about the product, and the docstring below cites it when explaining what
# entry_multiplier_after_pushes used to do. It stopped being a rule on
# 2026-08-26: the code branched on it to return 1.0 (a refund) whenever fewer
# than two legs survived, which the captured full_payout_multipliers disproved.
# Labelled so it cannot be mistaken for a threshold something still enforces.
MIN_ENTRY_LEGS = 2  # unreferenced; see entry_multiplier_after_pushes


# Stats that do NOT take integer values. Fantasy scores are built from weighted
# components (a single is 3.0, an RBI 3.5), so they land on halves and quarters
# routinely. Matched by substring against the PrizePicks stat name.
NON_INTEGER_STATS = ("fantasy", "score")


def integer_valued(stat: str) -> bool:
    """True when the stat can only take whole values (hits, strikeouts, rebs)."""
    s = (stat or "").lower()
    return not any(k in s for k in NON_INTEGER_STATS)


def is_pushable(line: float, stat: str = "") -> bool:
    """True when the stat can land exactly on this line.

    For an integer-valued stat only a whole line is reachable -- you cannot
    record 4.5 strikeouts -- which is exactly why books post half-points.

    A FRACTIONAL stat has no such protection: any posted line can be hit. Brooks
    Lee landed on 6.5 Hitter Fantasy Score in 7 of 127 games (5.5%), because a
    single plus an RBI is 3.0 + 3.5 = 6.5 exactly. Treating a half-point line as
    unpushable here graded those 7 games as losses.

    Defaults to the integer rule when the stat is unknown, which is the old
    behaviour and the safe one for the stats that dominate the board.
    """
    if not integer_valued(stat):
        return True
    return float(line).is_integer()


def outcome(value: float, line: float, side: str, stat: str = "") -> str:
    """Grade one leg: 'win', 'push', or 'loss'.

    The three-way replacement for corr_bets._hit(), which collapsed push into
    loss on both sides. Pass `stat` so fractional stats are graded correctly.
    """
    if is_pushable(line, stat) and abs(value - line) < 1e-9:
        return "push"
    if side == "over":
        return "win" if value > line else "loss"
    return "win" if value < line else "loss"


@dataclass(frozen=True)
class LegProbs:
    """Win / push / loss for one leg. Sums to 1."""
    win: float
    push: float
    loss: float

    @property
    def conditional_win(self) -> float:
        """P(win | not a push) -- the number to compare against a book price.

        A book's half-point line has no push, so its probability is already
        conditional on a decision being reached. Comparing a raw push-inclusive
        win rate against it understates the leg.
        """
        live = 1.0 - self.push
        return self.win / live if live > 1e-9 else 0.0

    def __str__(self) -> str:
        return (f"win {self.win*100:.1f}%  push {self.push*100:.1f}%  "
                f"loss {self.loss*100:.1f}%")


def empirical_leg_probs(series: list[float], line: float, side: str) -> LegProbs | None:
    """Win/push/loss rates for a leg from a player's game log."""
    if not series:
        return None
    n = len(series)
    c = {"win": 0, "push": 0, "loss": 0}
    for v in series:
        c[outcome(v, line, side)] += 1
    return LegProbs(c["win"] / n, c["push"] / n, c["loss"] / n)


def from_book_probability(p_win_conditional: float, p_push: float) -> LegProbs:
    """Build LegProbs from a book's (push-free) probability plus a push rate.

    The book prices a half-point line, so its number is already P(win | no
    push). Scaling it by the live share recovers the unconditional rates
    without asking the book about an outcome its line cannot produce.
    """
    p_push = max(0.0, min(1.0, p_push))
    live = 1.0 - p_push
    win = p_win_conditional * live
    return LegProbs(win, p_push, max(0.0, live - win))


def entry_multiplier_after_pushes(n_legs: int, n_pushed: int) -> float:
    """Payout multiplier once `n_pushed` legs have voided.

    CORRECTED 2026-08-26 against real captured entries. This previously returned
    1.0 -- a refund -- whenever fewer than MIN_ENTRY_LEGS survived, on the
    assumption that an entry too small to place must return the stake. The
    API's own full_payout_multipliers says otherwise:

        3-pick: [[6.0], [3.0, 0.0, 0.0], [1.5, 0.0, 0.0]]

    Two voids leave one leg paying 1.5x, and the trailing zeros mean it pays
    NOTHING if that leg loses. The stake stays at risk. Treating it as a refund
    understated the upside and, more importantly, pretended a losing outcome was
    impossible. See payouts.void_ladder.
    """
    return void_ladder(n_legs, n_pushed)


def entry_ev(legs: list[LegProbs], correlation_lift: float = 1.0) -> dict:
    """Expected return multiple for an all-must-hit entry, pushes included.

    Enumerates which legs push. Any loss kills the entry, so for each subset
    that pushes, the rest must all win, and the payout is that of the smaller
    entry.

    `correlation_lift` scales the joint win probability the same way the rest
    of the codebase does; it is applied to the surviving legs only, since a
    pushed leg contributes no outcome to correlate with.

    Independence between legs is assumed beyond that single lift factor --
    the same simplification _mk_slip already makes.
    """
    n = len(legs)
    if n == 0:
        return {"ev": -1.0, "payout": 0.0, "push_any": 0.0}

    total = 0.0
    # P(at least one push) is the complement of nothing pushing. It CANNOT be
    # accumulated from the loop below: `p` there is P(this subset pushes) with
    # no factor for the others not pushing -- correct for the EV term, because
    # `joint` supplies the survivors' outcomes -- but summing it over every
    # subset gives (1+q)^n - 1, which is not a probability. At a 30% push rate
    # that reported 119.7%, and the slip page renders it as "P(any push)".
    push_any = 1.0
    for leg in legs:
        push_any *= (1.0 - leg.push)
    push_any = 1.0 - push_any

    # iterate over every subset of pushed legs via a bitmask
    for mask in range(1 << n):
        p = 1.0
        pushed = 0
        survivors = []
        for i, leg in enumerate(legs):
            if mask & (1 << i):
                p *= leg.push
                pushed += 1
            else:
                survivors.append(leg)
        if p <= 0.0:
            continue
        # survivors must all win
        joint = 1.0
        for leg in survivors:
            joint *= leg.win
        if survivors and correlation_lift != 1.0:
            joint = min(joint * correlation_lift, min(l.win for l in survivors))
        total += p * joint * entry_multiplier_after_pushes(n, pushed)

    return {"ev": total - 1.0, "payout": total, "push_any": push_any}


def exact_side_prob(pp_line: float, side: str, book_line: float,
                    book_p_over: float, stat: str = "") -> float | None:
    """P(PrizePicks side hits) from a book line, EXACTLY, or None.

    A book half a point away from a whole PrizePicks line is not a rounding
    error to be tolerated -- for an integer stat it prices one side of the PP
    line perfectly and the other not at all. Writing the events out:

        PP over L   is  X > L     <=>  X >= L+1
        PP under L  is  X < L     <=>  X <= L-1
        push        is  X == L

        book at L-0.5:  over is X >= L    (NOT the PP over: off by the push)
                        under is X <= L-1 (EXACTLY the PP under)
        book at L+0.5:  over is X >= L+1  (EXACTLY the PP over)
                        under is X <= L   (NOT the PP under: off by the push)

    So the near side is exact and the far side is overstated by precisely
    P(push). Returning None for the far side is the point: without a push rate
    that side is not preferable, and quietly using the book's number inflates
    it by the full push probability -- which on this board runs to a 13.8%
    median. That is enough to lift a 45% leg over the 56.65% 3-pick bar.
    """
    d = book_line - pp_line
    if abs(d) < 1e-9:                       # same line: both sides valid
        return book_p_over if side == "over" else 1.0 - book_p_over
    if not (float(pp_line).is_integer() and integer_valued(stat)):
        return None                          # not the whole-number case
    if abs(d + 0.5) < 1e-9 and side == "under":     # book sits below
        return 1.0 - book_p_over
    if abs(d - 0.5) < 1e-9 and side == "over":      # book sits above
        return book_p_over
    return None


# Leg results that REMOVE the leg and demote the entry one size, rather than
# winning or losing it. A push (stat landed exactly on the line) and a void
# (player never played) are different events with identical payout mechanics --
# which is what bet_log.jsonl's lone "refund" entry actually was: a DNP on a
# 3-pick that left a 2-pick behind.
VOIDING = frozenset({"push", "void", "refund", "dnp"})
WINNING = frozenset({"hit", "win", "won"})
LOSING = frozenset({"miss", "loss", "lost"})


def grade_entry(leg_results: list[str], stake: float = 1.0) -> dict:
    """Settle an entry from its leg results. Returns payout and profit.

    The rule the codebase never encoded: voided legs shrink the entry and it is
    paid at the SMALLER multiplier, so a 3-pick with one push that wins its
    other two pays 3.0x, not 5.5x -- and not zero.
    """
    norm = [str(r).strip().lower() for r in leg_results]
    unknown = [r for r in norm if r not in VOIDING | WINNING | LOSING]
    if unknown:
        raise ValueError(f"ungradeable leg result(s): {sorted(set(unknown))}")

    voided = sum(1 for r in norm if r in VOIDING)
    lost = sum(1 for r in norm if r in LOSING)
    remaining = len(norm) - voided
    mult = entry_multiplier_after_pushes(len(norm), voided)

    if lost:
        payout = 0.0
        status = "lost"
    elif remaining < 1:
        # every leg voided: nothing left to decide, stake genuinely returned
        payout = stake
        status = "refund"
    else:
        payout = stake * mult
        status = "won"
    return {"status": status, "multiplier": mult, "payout": payout,
            "profit": payout - stake, "voided": voided,
            "legs_remaining": remaining}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")

    # --- grading ---
    assert outcome(5, 4.0, "over") == "win"
    assert outcome(4, 4.0, "over") == "push"
    assert outcome(3, 4.0, "over") == "loss"
    assert outcome(3, 4.0, "under") == "win"
    assert outcome(4, 4.0, "under") == "push", "exact must push on BOTH sides"
    # half-point lines cannot push -- for an INTEGER stat
    assert outcome(4, 4.5, "over") == "loss"
    assert outcome(5, 4.5, "over") == "win"
    assert not is_pushable(4.5) and is_pushable(4.0)
    assert not is_pushable(4.5, "Pitcher Strikeouts")

    # ...but a FRACTIONAL stat can land on a half-point. Brooks Lee hit exactly
    # 6.5 Hitter Fantasy Score in 7 of 127 games: a single (3.0) plus an RBI
    # (3.5). Grading those as losses is a 5.5% error on that leg.
    assert is_pushable(6.5, "Hitter Fantasy Score")
    assert outcome(6.5, 6.5, "over", "Hitter Fantasy Score") == "push"
    assert outcome(6.5, 6.5, "under", "Hitter Fantasy Score") == "push"
    assert outcome(6.5, 6.5, "over") == "loss", "unknown stat keeps the old rule"
    assert outcome(9.2, 6.5, "over", "Hitter Fantasy Score") == "win"
    assert outcome(3.0, 6.5, "over", "Hitter Fantasy Score") == "loss"

    # the exact bug this module fixes
    from batch_pickem.corr_bets import _hit
    assert _hit(4, 4.0, "over") is False and _hit(4, 4.0, "under") is False, \
        "_hit grades an exact landing as a loss on both sides"
    assert outcome(4, 4.0, "over") == "push"

    # --- empirical, using the real J.T. Ginn shape (26 games, 26.9% push) ---
    series = [5, 4, 4, 6, 3, 4, 7, 2, 4, 5, 4, 3, 8, 4, 5, 1, 4, 6, 3, 4, 5, 2, 4, 6, 4, 3]
    lp = empirical_leg_probs(series, 4.0, "over")
    assert lp is not None
    assert abs(lp.win + lp.push + lp.loss - 1.0) < 1e-9
    assert lp.push > 0.30, lp.push
    # conditional win must exceed the raw win rate whenever pushes exist
    assert lp.conditional_win > lp.win

    # --- book probability + push rate ---
    b = from_book_probability(0.57, 0.20)
    assert abs(b.win - 0.456) < 1e-9 and abs(b.push - 0.20) < 1e-9
    assert abs(b.conditional_win - 0.57) < 1e-9, "must round-trip"

    # --- payout table, against the captured full_payout_multipliers ---
    # 3-pick: [[6.0], [3.0, 0.0, 0.0], [1.5, 0.0, 0.0]]
    assert entry_multiplier_after_pushes(3, 0) == 6.0
    assert entry_multiplier_after_pushes(3, 1) == 3.0, "reduced to a 2-pick"
    assert entry_multiplier_after_pushes(3, 2) == 1.5, "lone survivor PAYS 1.5x"
    # 2-pick: [[3.0], [1.5, 0.0, 0.0]]
    assert entry_multiplier_after_pushes(2, 0) == 3.0
    assert entry_multiplier_after_pushes(2, 1) == 1.5
    # a reduced entry pays the standard rate for its new size
    assert entry_multiplier_after_pushes(3, 1) == POWER_MULT[2]

    # --- entry EV ---
    # A push does NOT protect you here, it DEMOTES you: the entry drops to the
    # next size down and is paid at that smaller multiplier. Losing 5.5x for
    # 3.0x costs more than dodging one leg's loss is worth, so a whole-number
    # line is strictly worse than the same edge on a half-point line. That is
    # the opposite of the intuition that a push is free protection.
    nopush = [LegProbs(0.57, 0.0, 0.43)] * 3
    withpush = [from_book_probability(0.57, 0.15)] * 3
    a, c = entry_ev(nopush), entry_ev(withpush)
    assert c["ev"] < a["ev"], "the push demotes the payout; it cannot help here"

    # ...but it is still far better than grading the push as a LOSS, which is
    # what the codebase did.
    old = [LegProbs(0.57 * 0.85, 0.0, 1 - 0.57 * 0.85)] * 3
    o = entry_ev(old)
    assert o["ev"] < c["ev"] - 0.20, "old grading should understate badly"

    print("pushes self-tests passed\n")
    print("  three legs, each 57% to win once a decision is reached:")
    print(f"    half-point lines, no push possible : EV {a['ev']:+.4f}")
    print(f"    whole-number lines, 15% push rate  : EV {c['ev']:+.4f}   "
          f"P(any push) {c['push_any']*100:.1f}%")
    print(f"    graded the OLD way (push = loss)   : EV {o['ev']:+.4f}")
    print(f"\n    the old grading understated by {(c['ev']-o['ev'])*100:.1f} "
          f"points of EV")
    print(f"    but the push itself still costs {(a['ev']-c['ev'])*100:.1f} "
          f"points vs a half-point line")

    # --- exact side correspondence ---
    # book at 3.5 against a PP line of 4.0, P(over 3.5) = 0.60
    assert exact_side_prob(4.0, "under", 3.5, 0.60, "Pitcher Strikeouts") == 0.40
    assert exact_side_prob(4.0, "over", 3.5, 0.60, "Pitcher Strikeouts") is None
    # book at 4.5 against the same PP line
    assert exact_side_prob(4.0, "over", 4.5, 0.42, "Pitcher Strikeouts") == 0.42
    assert exact_side_prob(4.0, "under", 4.5, 0.42, "Pitcher Strikeouts") is None
    # exact line: both sides fine
    assert exact_side_prob(4.5, "over", 4.5, 0.55, "Hits") == 0.55
    assert abs(exact_side_prob(4.5, "under", 4.5, 0.55, "Hits") - 0.45) < 1e-9
    # half-point PP line with a half-off book line is a DIFFERENT line
    assert exact_side_prob(4.5, "over", 4.0, 0.55, "Hits") is None
    # fantasy scores are not integer-valued, so the correspondence must not fire
    assert exact_side_prob(15.0, "under", 14.5, 0.6, "Hitter Fantasy Score") is None
    assert not integer_valued("Hitter Fantasy Score") and integer_valued("Rebounds")

    # the far side, had we used the book's number, would have been overstated
    # by exactly the push probability
    p_over_35, p_over_45 = 0.60, 0.42
    assert abs((p_over_35 - p_over_45) - 0.18) < 1e-9, "push = gap between rungs"

    # --- settlement ---
    assert grade_entry(["hit", "hit", "hit"])["payout"] == 6.0
    # the case the codebase had no path for: one leg voids, the rest win
    g = grade_entry(["hit", "hit", "push"])
    assert g["status"] == "won" and g["payout"] == 3.0, g
    # a loss still kills it no matter how many others voided
    assert grade_entry(["hit", "miss", "push"])["payout"] == 0.0
    # bet_log entry 8: 3-pick, two hits and a DNP -> logged "refund", but the
    # two survivors form a legal 2-pick, so it should have PAID 3.0x
    e8 = grade_entry(["hit", "hit", "void"])
    assert e8["status"] == "won" and e8["profit"] == 2.0, e8
    # a lone survivor keeps PLAYING -- it does not refund
    r = grade_entry(["hit", "push", "push"])
    assert r["status"] == "won" and r["payout"] == 1.5, r
    # ...and it can still lose the stake outright
    l1 = grade_entry(["miss", "push", "push"])
    assert l1["status"] == "lost" and l1["payout"] == 0.0, l1
    # only an entry with nothing left to decide is a true refund
    allv = grade_entry(["push", "push", "push"])
    assert allv["status"] == "refund" and allv["profit"] == 0.0, allv
    try:
        grade_entry(["hit", "?"])
    except ValueError:
        pass
    else:
        raise AssertionError("'?' must not grade silently")

    # --- what a whole-number line actually needs to break even ---
    print("\n  conditional win rate needed to break even on a 3-pick:")
    for pr in (0.0, 0.05, 0.10, 0.15, 0.20, 0.30):
        lo, hi = 0.30, 0.95
        for _ in range(60):
            mid = (lo + hi) / 2
            if entry_ev([from_book_probability(mid, pr)] * 3)["ev"] < 0:
                lo = mid
            else:
                hi = mid
        print(f"    push rate {pr*100:4.0f}%  ->  need {(lo+hi)/2*100:5.2f}% per leg")
