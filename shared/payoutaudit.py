"""Is the payout table this project prices with the one the app actually pays?

WHY THIS EXISTS
---------------
`batch_pickem.payouts.POWER_MULT` is a constant: a 3-pick pays 6.0x. Every EV
number in this codebase multiplies by it. The account now holds 59 entries with
the multiplier PrizePicks actually quoted, and they do not agree:

    3-pick   model 6.00   observed median 5.75   range 3.00 to 6.20
             exactly 6.0x on 13 of 30 entries

So the assumed table is right on fewer than half the 3-picks, and averages
about 11% high. That is not a rounding issue. EV is (p x M) - 1, so an M that
is 11% high moves EV 11 POINTS -- larger than any edge this project has ever
claimed to find, and always in the flattering direction.

WHAT THE LADDER MEANS
---------------------
`full_payout_multipliers` is a list indexed by how far the entry fell short:

    3-pick   [[6.0], [3.0, 0, 0], [1.5, 0, 0]]
              all 3    one gone    two gone

`ladder[0][0]` equals amount_to_win / amount_bet on all 59 entries, which is
what pins the reading down.

The rungs below the top are not consolation prizes for a LOST leg -- they are
where a PUSHED leg lands you. A leg that ties the line is removed and the entry
is re-priced as the smaller entry, so a 3-pick quoted at 6.0x pays 3.0x and
still reports is_perfect_lineup, because nothing lost. Three entries in this
account did exactly that. A model that prices a push as a refund is wrong in
the same direction as everything else here.

WHAT IS DELIBERATELY EXCLUDED
-----------------------------
Protected and promo entries are a different product with a different ladder.
Averaging them in compares bets that were never the same bet, and there are
few enough of them that they would move the median on their own.
"""

from __future__ import annotations

import json
import statistics

from batch_pickem.payouts import POWER_MULT
from shared import db

# Below this, a per-size figure is a description of a handful of bets. Reported
# anyway -- hiding it implies the sizes shown were the only ones played -- but
# flagged, and never used to override the model's table.
MIN_ENTRIES = 5


def quotes(include_protected: bool = False,
           include_promo: bool = False) -> list[dict]:
    """Every entry whose quoted multiplier can be recovered.

    Prefers the ladder, falling back to amount_to_win / amount_bet. The two
    agree everywhere they are both present; the fallback exists so an entry
    captured before payout_ladder was stored still counts.
    """
    out = []
    for r in db.connect().execute(
            """SELECT entry_id, parlay_count, game_mode, result, created_at,
                      amount_bet_cents, amount_to_win_cents, amount_won_cents,
                      payout_ladder, pick_protection, promo_tag,
                      is_perfect_lineup
               FROM entries
               WHERE parlay_count > 0 AND amount_bet_cents > 0
               ORDER BY created_at"""):
        if r["pick_protection"] and not include_protected:
            continue
        if r["promo_tag"] and not include_promo:
            continue
        ladder = None
        if r["payout_ladder"]:
            try:
                ladder = json.loads(r["payout_ladder"])
            except (ValueError, TypeError):
                ladder = None
        quoted = None
        if ladder and ladder[0]:
            quoted = float(ladder[0][0])
        elif r["amount_to_win_cents"]:
            quoted = r["amount_to_win_cents"] / r["amount_bet_cents"]
        if not quoted:
            continue
        out.append({
            "entry_id": r["entry_id"], "size": r["parlay_count"],
            "game_mode": r["game_mode"], "result": r["result"],
            "created_at": r["created_at"], "quoted": quoted, "ladder": ladder,
            "model": POWER_MULT.get(r["parlay_count"]),
            "stake_cents": r["amount_bet_cents"],
            "paid_cents": r["amount_won_cents"],
            "perfect": bool(r["is_perfect_lineup"]),
        })
    return out


def audit() -> list[dict]:
    """Model multiplier against the ones actually offered, per entry size.

    `ev_points` is the number to read. EV is (p x M) - 1, so pricing with an M
    that is `e` too high overstates EV by exactly `e` of the stake at the
    probability the model considers break-even. A positive value means the
    model is flattering itself.
    """
    by: dict[int, list[dict]] = {}
    for q in quotes():
        if q["model"]:
            by.setdefault(q["size"], []).append(q)

    rows = []
    for size in sorted(by):
        qs = by[size]
        m = POWER_MULT[size]
        v = sorted(x["quoted"] for x in qs)
        exact = sum(1 for x in v if abs(x - m) < 1e-9)
        ratio = statistics.mean(x / m for x in v)
        rows.append({
            "size": size, "n": len(v), "model": m,
            "median": statistics.median(v), "min": v[0], "max": v[-1],
            "exact": exact, "exact_share": exact / len(v),
            "mean_ratio": ratio,
            # Positive = the model prices a bigger payout than was on offer.
            "ev_points": 1.0 - ratio,
            "thin": len(v) < MIN_ENTRIES,
        })
    return rows


def summary() -> dict:
    """One honest sentence about whether the priced table can be trusted."""
    rows = [r for r in audit() if not r["thin"]]
    if not rows:
        return {"n": 0, "verdict": "not enough entries to audit the table",
                "rows": audit()}
    # Weighted by entries, so a size played twice does not carry a size played
    # thirty times.
    n = sum(r["n"] for r in rows)
    ev = sum(r["ev_points"] * r["n"] for r in rows) / n
    worst = max(rows, key=lambda r: abs(r["ev_points"]))
    exact = sum(r["exact"] for r in rows) / n
    if abs(ev) < 0.01:
        verdict = "the priced table matches what was offered"
    elif ev > 0:
        verdict = "the priced table is OPTIMISTIC"
    else:
        verdict = "the priced table is conservative"
    return {
        "n": n, "verdict": verdict, "ev_points": ev, "exact_share": exact,
        "worst_size": worst["size"], "worst_points": worst["ev_points"],
        "rows": audit(),
        "why": (
            f"{n} entries carry the multiplier the app quoted. The assumed "
            f"table matched it exactly on {exact:.0%} of them, and averages "
            f"{abs(ev):.1%} {'high' if ev > 0 else 'low'} -- so every EV this "
            f"project prints for these sizes is about {abs(ev) * 100:.0f} "
            f"points {'better' if ev > 0 else 'worse'} than the board on offer. "
            f"Worst at {worst['size']}-pick ({worst['ev_points']:+.1%})."),
    }


def measured_power(min_entries: int = MIN_ENTRIES) -> dict[int, float]:
    """A POWER_MULT built from what was quoted, for sizes with enough data.

    The MEDIAN, not the mean: the distribution has a long tail down toward
    heavily goblin-laden entries, and a mean would let a few of those set the
    price for every entry.

    Offered as a measurement, not installed as a default. The quoted multiplier
    depends on the legs chosen, so a single number per size is a summary of a
    distribution and using it as a constant repeats the original mistake with
    better-sourced numbers.
    """
    return {r["size"]: r["median"] for r in audit()
            if r["n"] >= min_entries}


def demotions() -> list[dict]:
    """Entries that lost no leg and still paid a lower rung.

    That is a PUSH, and it is the case a refund-shaped model gets wrong. Every
    row here is money the entry did not receive despite nothing missing.
    """
    out = []
    for q in quotes(include_protected=True, include_promo=True):
        if not q["perfect"] or not q["paid_cents"] or not q["stake_cents"]:
            continue
        paid = q["paid_cents"] / q["stake_cents"]
        if paid >= q["quoted"] - 1e-9:
            continue
        rung = None
        for i, sub in enumerate(q["ladder"] or []):
            if sub and abs(sub[0] - paid) < 1e-6:
                rung = i
                break
        out.append({
            "entry_id": q["entry_id"], "created_at": q["created_at"],
            "size": q["size"], "quoted": q["quoted"], "paid": paid,
            "rung": rung,
            "legs_removed": rung,
            "cost_cents": round((q["quoted"] - paid) * q["stake_cents"]),
        })
    return out


def stats() -> dict:
    """Everything the page and the doctor need, in one query pass."""
    d = demotions()
    s = summary()
    return {
        **s,
        "measured": measured_power(),
        "demotions": d,
        "demotion_cost_cents": sum(x["cost_cents"] for x in d),
    }
