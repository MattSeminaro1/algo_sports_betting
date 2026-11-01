"""The payouts PrizePicks ACTUALLY quoted, read off the account's own entries.

    python -m run.real_odds              # observed table vs the priced table
    python -m run.real_odds --ladders    # every distinct ladder, with counts

WHY THIS EXISTS
---------------
Every expected value in this system is a probability multiplied by a payout, and
the payout came from a hardcoded table. That table has been wrong before: it
priced 3-picks at 6.0x while the app quoted 5.5x, so every EV was overstated by
9% and the daily report still tells a human to "verify app payout >= breakeven"
because the number could not be trusted.

IT DID NOT HAVE TO BE GUESSED. `entries.payout_ladder` is the ladder PrizePicks
quoted for a real entry, and the account batch (prediction/pp_account.py,
run by `algo - account batch`) has been storing it for 480 of
them. Nothing read it. Measured 2026-10-06 over 107 three-leg prizepools
entries:

    34 entries    5.5x      <- the most common real payout
    32 entries    6.0x      <- what POWER_MULT assumes for every 3-pick
    41 entries    37 other distinct ladders

So the assumed figure is not even the modal one, and a single number per leg
count cannot describe a payout that genuinely varies entry to entry.

WHAT THE LADDER IS
------------------
A list, best outcome first, of [payout, ...] by how many legs come in -- the
flex structure. Element 0 is the all-correct multiple, which is the only one a
power play can pay:

    3-leg:  ((5.5,), (2.7, 0.0, 0.0), (1.3, 0.0, 0.0))
             all 3     2 of 3           1 of 3

THIS REPORTS, IT DOES NOT REPRICE. Replacing POWER_MULT from here would be
wrong twice over: the account plays `prizepools` while the recommender prices
power plays, and `entry_legs` is EMPTY (0 rows for 480 entries), so a ladder
cannot yet be attributed to the tiers of the legs that earned it. Until that is
captured, the honest use of this data is to say how far the priced table sits
from observed reality -- which is a number worth seeing every day, and is what
the report's "verify the app" caveat has been standing in for.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict

from shared import db


def top_multiple(ladder_json: str | None) -> float | None:
    """The all-correct payout -- element 0 of the ladder, however it is nested.

    The stored shape is inconsistent across captures: numbers arrive as floats
    (5.5) and as ints (6), and the rung is sometimes a bare number rather than a
    list. `pickem` rows store something else entirely -- '0', '1', '2' -- which
    is a capture bug rather than a payout and is why those are skipped here
    instead of being averaged into the answer.
    """
    if not ladder_json:
        return None
    try:
        lad = json.loads(ladder_json)
    except Exception:                               # noqa: BLE001
        return None
    if not isinstance(lad, list) or not lad:
        return None

    first = lad[0]
    if isinstance(first, list):
        first = first[0] if first else None
    try:
        val = float(first)
    except (TypeError, ValueError):
        return None
    # A real payout is a multiple of the stake and always exceeds it.
    return val if val > 1.0 else None


def observed() -> dict:
    """{(game_mode, legs): Counter of real top multiples}."""
    out: dict = defaultdict(Counter)
    for r in db.connect().execute(
            "SELECT game_mode, parlay_count, payout_ladder FROM entries "
            "WHERE payout_ladder IS NOT NULL"):
        m = top_multiple(r["payout_ladder"])
        if m is not None:
            out[(r["game_mode"] or "?", r["parlay_count"])][m] += 1
    return out


def report(show_ladders: bool = False) -> None:
    from batch_pickem.payouts import POWER_MULT

    obs = observed()
    if not obs:
        print("no payout ladders captured yet -- run `python -m "
              "prediction.pp_account --daily` first")
        return

    print(f"{'game_mode':14} {'legs':>4} {'n':>4} {'observed':>26} "
          f"{'priced':>7} {'gap':>8}")
    for mode, legs in sorted(obs):
        counts = obs[(mode, legs)]
        n = sum(counts.values())
        modal, modal_n = counts.most_common(1)[0]
        shown = ", ".join(f"{m:g}x{c}" for m, c in counts.most_common(3))
        priced = POWER_MULT.get(legs)
        gap = ("" if priced in (None, 0) else
               f"{(priced - modal) / priced:+.0%}")
        print(f"{mode:14} {legs:4} {n:4} {shown:>26} "
              f"{(f'{priced:g}' if priced else '-'):>7} {gap:>8}")

    print()
    print("observed = the real all-correct multiple from entries.payout_ladder,")
    print("           most common first. priced = batch_pickem.payouts."
          "POWER_MULT.")
    print("gap      = how far the priced table sits ABOVE the modal reality;")
    print("           a positive gap means every EV at that size is overstated.")
    print()
    print("Treat the comparison as directional: the account plays prizepools")
    print("while the recommender prices power plays, and entry_legs is empty")
    print("so no ladder can yet be attributed to its legs' tiers.")

    if show_ladders:
        print()
        print("--- every distinct ladder ---")
        shapes: dict = defaultdict(Counter)
        for r in db.connect().execute(
                "SELECT game_mode, parlay_count, payout_ladder FROM entries "
                "WHERE payout_ladder IS NOT NULL"):
            if top_multiple(r["payout_ladder"]) is not None:
                shapes[(r["game_mode"] or "?",
                        r["parlay_count"])][r["payout_ladder"]] += 1
        for key in sorted(shapes):
            print(f"  {key[0]} {key[1]}-leg:")
            for lad, cnt in shapes[key].most_common(6):
                print(f"      x{cnt:<4} {lad}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ladders", action="store_true",
                    help="also print every distinct ladder with its count")
    args = ap.parse_args()
    report(show_ladders=args.ladders)


if __name__ == "__main__":
    main()
