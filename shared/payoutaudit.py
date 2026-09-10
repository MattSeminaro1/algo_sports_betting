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

PrizePicks sends this ladder two ways. Newer entries carry the list of rungs
above. Older ones carry a dict keyed by miss count with a bare multiplier:
`{"0": 6.0, "1": 3.0}`. `_normalize_ladder` folds both into the list form, so
everything below only ever sees `[[6.0], [3.0], ...]`.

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
# accountstore imported for the side effect: it registers the `entries` and
# `entry_legs` schemas every query here reads. Relying on some other module
# having imported it first is a dependency by luck, and this module is now
# called from the recommendations path, which imports neither.
from shared import accountstore, db  # noqa: F401

# Below this, a per-size figure is a description of a handful of bets. Reported
# anyway -- hiding it implies the sizes shown were the only ones played -- but
# flagged, and never used to override the model's table.
MIN_ENTRIES = 5


def _normalize_ladder(raw) -> list[list[float]] | None:
    """Fold PrizePicks' two payout-ladder encodings into one list-of-rungs form.

    Newer entries store a list: `[[6.0], [3.0, 0, 0], [1.5, 0, 0]]`. Older ones
    store a dict keyed by miss count with a bare multiplier: `{"0": 6.0,
    "1": 3.0}`. Both mean the same thing -- rung i is the payout after i legs
    are gone -- and every caller here was written for the list. Returns rungs as
    `[[mult], ...]`, or None if nothing usable is present.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return None
    if isinstance(raw, dict):
        try:
            raw = [v for _, v in sorted((int(k), v) for k, v in raw.items())]
        except (ValueError, TypeError):
            return None
    if not isinstance(raw, list):
        return None
    out: list[list[float]] = []
    for rung in raw:
        if isinstance(rung, (list, tuple)):
            out.append([float(x) for x in rung])
        elif rung is None:
            out.append([])
        else:
            out.append([float(rung)])
    return out or None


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
        ladder = _normalize_ladder(r["payout_ladder"]) if r["payout_ladder"] else None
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


# Entry sizes whose quote spread is measured well enough to price against.
# Below this the percentiles are just the two or three quotes themselves.
MIN_FOR_BAND = 10


def _pctile(v: list[float], p: float) -> float:
    v = sorted(v)
    return v[min(len(v) - 1, int(p * len(v)))]


def quote_distribution(size: int | None = None) -> dict[int, dict]:
    """The spread of multipliers actually quoted, per entry size.

    NOT a better constant. The point of the spread is that composition does not
    predict it -- two all-standard 3-picks in this account were quoted 6.00x and
    5.50x -- so the honest use is to price a recommendation across the range
    rather than at any single point in it.
    """
    by: dict[int, list[float]] = {}
    for q in quotes():
        by.setdefault(q["size"], []).append(q["quoted"])
    out = {}
    for n, v in by.items():
        if size is not None and n != size:
            continue
        out[n] = {
            "n": len(v), "p10": _pctile(v, 0.10), "p25": _pctile(v, 0.25),
            "median": statistics.median(v), "mean": statistics.mean(v),
            "max": max(v), "min": min(v),
            "priced": POWER_MULT.get(n),
            "usable": len(v) >= MIN_FOR_BAND,
        }
    return out


def flex_corroboration() -> dict:
    """Has a FLEX entry ever been placed, let alone settled?

    FLEX_MULT is twelve numbers -- four sizes with two or three partial-payout
    rungs each -- and not one of them has been observed. Every entry in this
    account is game_mode='prizepools'.

    Nothing live reads them today: the only path is
    PayoutTable.multipliers(n, 'flex') -> ev.best_entry_type ->
    batch_pickem.optimize, which nothing imports. This exists so that when the
    optimizer IS built, the question "on what evidence?" already has a
    function to ask rather than needing to be remembered.

    A flex ladder is recognisable in the raw data: it pays on MORE than one
    outcome per rung. Every ladder seen so far pays on exactly one, except the
    pick_protection entries -- and protection is not flex.
    """
    con = db.connect()
    modes = {r["game_mode"]: r["n"] for r in con.execute(
        "SELECT game_mode, COUNT(*) n FROM entries GROUP BY game_mode")}
    multi = 0
    for r in con.execute(
            "SELECT payout_ladder FROM entries WHERE payout_ladder IS NOT NULL"):
        lad = _normalize_ladder(r["payout_ladder"])
        if not lad:
            continue
        if any(sum(1 for v in sub if v) > 1 for sub in lad):
            multi += 1
    return {
        "entries": sum(modes.values()), "game_modes": modes,
        "flex_entries": modes.get("flex", 0),
        "multi_payout_ladders": multi,
        "corroborated": bool(modes.get("flex")),
        "why": ("no flex entry has ever been placed -- every entry is "
                + ", ".join(f"{k}={v}" for k, v in sorted(modes.items()))
                + f"; {multi} ladder(s) pay on more than one outcome per rung, "
                  f"which is pick_protection rather than flex"),
    }


def corroboration(size: int) -> dict:
    """Has the priced multiplier for this entry size ever been OBSERVED?

    POWER_MULT carries 2 through 6. Only 2 and 3 have ever been quoted to this
    account -- 4, 5 and 6 come from "the widely-published US standard tables"
    per payouts.py's own docstring, and nothing has checked them.

    That matters more here than it would elsewhere, because the sizes that ARE
    observed turned out not to be constants: a 3-pick priced at 6.00x was
    quoted anywhere from 3.25x to 6.20x. A published table that is wrong by a
    factor on the sizes we can see is not more trustworthy on the sizes we
    cannot.

    So an EV computed for a 4-pick is an assumption multiplied by a
    probability, and it must not sit unlabelled beside an EV computed from a
    measured multiplier.
    """
    priced = POWER_MULT.get(size)
    d = quote_distribution(size).get(size)
    n = d["n"] if d else 0
    return {
        "size": size, "priced": priced, "quotes": n,
        "median": d["median"] if d else None,
        "min": d["min"] if d else None,
        "max": d["max"] if d else None,
        "corroborated": bool(n),
        "why": (f"{n} observed quote(s), median {d['median']:.2f}x"
                if n else
                "never quoted to this account -- the multiplier is the "
                "published table, unverified"),
    }


def ev_band(joint: float, size: int) -> dict | None:
    """EV of an entry at the multipliers this account has actually been quoted.

    The number a recommendation leads with is EV at the priced multiplier, and
    it is the most optimistic number on the page: it assumes the quote will be
    the best one in the distribution. `ev_p25` is the same entry if the app
    quotes what it quoted on a quarter of past entries.

    On real numbers the gap is not decorative. A 3-pick of three 55% legs
    prices at -0.2% and is -8.5% at p25 -- the multiplier uncertainty is wider
    than any edge this project has ever claimed.
    """
    d = quote_distribution(size).get(size)
    if not d or not d["usable"] or not d["priced"]:
        return None
    ev = {k: joint * d[k] - 1 for k in ("priced", "median", "p25", "p10")}
    return {
        **ev, "joint": joint, "size": size, "n": d["n"],
        "mult": {k: d[k] for k in ("priced", "median", "p25", "p10")},
        # The only honest gate: an entry that is positive at the priced
        # multiplier and negative at p25 is a bet on getting a good quote, not
        # a bet on the legs.
        "robust": ev["p25"] > 0,
        "spread_points": ev["priced"] - ev["p25"],
    }


# Stats that overlap MECHANICALLY: a run scored is a component of
# Hits+Runs+RBIs, so two teammates holding those two stats are linked by
# arithmetic rather than by game script. Derived from the same reasoning as
# shared.correlations, which found lifts replicate only where mechanical.
def reduction_evidence() -> dict:
    """Why two identically-composed all-standard 3-picks were quoted differently.

    Every entry whose legs are fully known, with its same-team pairs and the
    multiplier it was quoted. This is EVIDENCE, deliberately not a rule: at the
    time of writing it rests on three MLB same-team hitter pairs, two reduced
    and one not.

    The pattern is that the two reduced pairs both held {Runs, Hits+Runs+RBIs}
    -- mechanically overlapping stats -- while the pair quoted at full price
    held {Total Bases, Hits}. If that holds up it means PrizePicks prices
    exactly the correlations this project measured as real, which would be a
    good reason to expect the reduction rather than be surprised by it.
    """
    rows = []
    for r in db.connect().execute(
            """SELECT e.entry_id, e.created_at, e.parlay_count n,
                      1.0*e.amount_to_win_cents/e.amount_bet_cents AS quoted,
                      COUNT(l.leg_id) have
               FROM entries e JOIN entry_legs l ON l.entry_id = e.entry_id
               WHERE e.amount_bet_cents > 0 AND e.amount_to_win_cents > 0
               GROUP BY e.entry_id HAVING have = e.parlay_count
               ORDER BY e.created_at"""):
        legs = [dict(x) for x in db.connect().execute(
            "SELECT player, team, league, stat, odds_type FROM entry_legs "
            "WHERE entry_id = ? ORDER BY leg_id", (r["entry_id"],))]
        # A leg with no team is not on "the same team" as another leg with no
        # team -- grouping them would invent a same-team pair out of two gaps
        # in the data, which is the one reading this evidence must not support.
        teams = [x["team"] for x in legs if x["team"]]
        pairs = []
        for t in {x for x in teams if teams.count(x) > 1}:
            same = [x for x in legs if x["team"] == t]
            pairs.append({"team": t,
                          "league": same[0]["league"],
                          "stats": sorted(x["stat"] or "" for x in same),
                          "players": [x["player"] for x in same]})
        model = POWER_MULT.get(r["n"])
        rows.append({
            "entry_id": r["entry_id"], "created_at": r["created_at"],
            "size": r["n"], "quoted": r["quoted"], "priced": model,
            "reduced": bool(model and r["quoted"] < model - 1e-9),
            "tiers": sorted({x["odds_type"] for x in legs}),
            "same_team_pairs": pairs,
        })
    reduced = [r for r in rows if r["reduced"]]
    full = [r for r in rows if not r["reduced"]]
    return {
        "n": len(rows), "reduced": len(reduced),
        "rows": rows,
        "why": (
            f"{len(rows)} entries have every leg's tier and team known. "
            f"{len(reduced)} were quoted BELOW the priced table and "
            f"{len(full)} at or above it. Tier composition does not separate "
            f"them -- all-standard 3-picks appear in both groups -- so the "
            f"multiplier is not predictable from what this project can see "
            f"before placing."),
    }


def stats() -> dict:
    """Everything the page and the doctor need, in one query pass."""
    d = demotions()
    s = summary()
    return {
        **s,
        "measured": measured_power(),
        "demotions": d,
        "demotion_cost_cents": sum(x["cost_cents"] for x in d),
        "spread": quote_distribution(),
        "evidence": reduction_evidence(),
    }
