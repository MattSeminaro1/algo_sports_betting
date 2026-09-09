"""Is any part of the standard board not a coin flip, and how far off is it?

Two questions that belong together, because either alone misleads.

WHERE, IF ANYWHERE, DOES THE BOARD DEVIATE
A standard-tier line is meant to be a 50/50. A stat type whose over lands
consistently away from 50% is either a soft line or a grading bug. This needs
no book and no closing line, so it works on the whole archive rather than the
handful of games where a book quote survives -- it is the cheapest edge search
available and the one that can run every night.

Today it finds nothing. Every stat sits within one standard error of a coin
flip (largest |z| = 0.94, on hits). That is a RESULT, not an absence of one:
it says the per-stat edge people look for first is not there at this sample
size, and the number to watch is whether that survives more slates.

HOW MUCH EDGE WOULD BE NEEDED ANYWAY
The other half. Even a stat that deviated would have to clear the payout, and
`required_edge` says by how much: at the multipliers this account was actually
quoted, a 3-pick needs about 56.7% per leg where the board delivers 50.3%.
Six and a half points. Printing the deviation without the bar it has to clear
is how a 2-point wobble starts looking like a strategy.

WHY z IS COMPUTED ON GAMES
Legs inside one game share a pitcher, a park and a game script, so they are
not independent draws. Using legs would divide the standard error by a factor
of five and manufacture significance out of a single afternoon -- the exact
error that produced this project's earlier 14-to-36 point "calibration gap".
"""

from __future__ import annotations

from shared import db, outcomestore  # noqa: F401 -- registers graded_legs

# Below this many games a z-score is arithmetic on noise. Deviations are still
# reported -- hiding a bucket implies the split was exhaustive -- but never
# flagged.
MIN_GAMES = 20

# |z| beyond this, on enough games, is worth a second look. Two, not three:
# this is a screen for where to look next, not a decision to bet.
FLAG_Z = 2.0


# A flash rate below this many graded flashes is arithmetic on noise, and the
# thing it would replace -- a 0.75 constant -- is at least stable. Flashes are
# rare and single-use, so this bar is reached slowly and on purpose.
MIN_FLASHES = 30


def flash_hit_rate(league: str | None = None) -> dict | None:
    """How often a flash-sale line was actually beaten.

    The number daily.py falls back to FLASH_DEFAULT_PROB for. A flash is priced
    off the gap between the ordinary line and the discounted one, and until
    2026-09-08 the discounted line was never stored -- `is_promo` recorded that
    a discount existed, not what it was -- so this could not be computed at all
    and every non-MLB flash was published at a guessed 0.75.

    Graded against the FLASH line, not `over_hit`, which is computed against
    the ordinary one. That difference is the entire point: a flash is a
    discount, and grading it at the undiscounted line measures a bet nobody
    placed.

    POOLED unless a league is named, and thin by construction. The lesson from
    correlation lifts applies -- a per-league flash rate on four samples is a
    number that will not replicate.
    """
    sql = ("SELECT COUNT(*) n, "
           "       SUM(CASE WHEN g.value > b.flash_line THEN 1 ELSE 0 END) hits "
           "FROM graded_legs g JOIN board b USING(projection_id) "
           "WHERE b.flash_line IS NOT NULL AND g.value IS NOT NULL "
           "  AND g.is_push = 0")
    args: tuple = ()
    if league:
        sql += " AND b.league = ?"
        args = (league,)
    try:
        r = db.connect().execute(sql, args).fetchone()
    except Exception:  # noqa: BLE001 -- an unmigrated database is not a rate
        return None
    n = int(r["n"] or 0)
    if not n:
        return None
    hits = int(r["hits"] or 0)
    return {"n": n, "hits": hits, "rate": hits / n,
            "thin": n < MIN_FLASHES, "league": league or "ALL"}


def _z(rate: float | None, games: int) -> float | None:
    """Deviation from a coin flip, in standard errors, counting GAMES."""
    if rate is None or not games:
        return None
    return (rate - 0.5) / ((0.25 / games) ** 0.5)


def by(dimension: str, tier: str = "standard") -> list[dict]:
    """Standard-tier hit rate per stat or league, with a games-based z."""
    col = {"stat": "stat_key", "league": "league"}.get(dimension)
    if not col:
        return []
    rows = []
    for r in db.connect().execute(
            f"""SELECT {col} AS bucket, COUNT(*) AS legs,
                       COUNT(DISTINCT game_id) AS games,
                       ROUND(AVG(over_hit), 4) AS over_rate
                FROM graded_legs
                WHERE tier = ? AND is_push = 0 AND {col} IS NOT NULL
                GROUP BY bucket ORDER BY legs DESC""", (tier,)):
        d = dict(r)
        d["z"] = _z(d["over_rate"], d["games"])
        d["thin"] = d["games"] < MIN_GAMES
        d["flagged"] = bool(d["z"] is not None and not d["thin"]
                            and abs(d["z"]) >= FLAG_Z)
        rows.append(d)
    return rows


def tier_prob(tier: str, fallback: float | None = None,
              min_games: int = MIN_GAMES) -> dict:
    """How often a leg of this tier actually lands, with its evidence.

    payouts.py carries IMPLIED_GOBLIN_PROB_2PICK = 0.750 and _3PICK = 0.714,
    inferred by assuming PrizePicks holds its house edge constant across entry
    types. That was a reasonable guess when there was nothing to check it
    against. There is now: 5,365 goblin legs across 67 games land at 0.659.

    The gap is not academic. daily.py prices goblin entries with the inferred
    numbers, which overstates a 2-pick-plus-goblin by 9.1 EV points and a
    3-pick by 4.8 -- an assumption about the house's behaviour standing in for
    a measurement of it.

    Falls back to the inferred constant when the archive is too thin, and says
    which it used. An unmeasured tier priced off a guess is fine as long as
    nothing downstream can mistake it for evidence.

    Uses the OVER rate, which is the goblin side: a goblin is the softened
    line, and the two wager_sides populations agree (65.5% both-sides, 67.2%
    over-only), so there is no hidden split here of the kind demons have.
    """
    r = db.connect().execute(
        "SELECT COUNT(*) legs, COUNT(DISTINCT game_id) games, "
        "AVG(over_hit) rate FROM graded_legs "
        "WHERE tier = ? AND is_push = 0", (tier,)).fetchone()
    legs, games, rate = r["legs"] or 0, r["games"] or 0, r["rate"]
    ok = bool(legs and rate is not None and games >= min_games)
    return {
        "tier": tier,
        "p": rate if ok else fallback,
        "source": "measured" if ok else "inferred",
        "measured": rate, "fallback": fallback,
        "legs": legs, "games": games, "min_games": min_games,
        "why": (f"{legs:,} legs across {games} games"
                if ok else
                f"only {games} game(s) -- below {min_games}, so the "
                f"inferred constant stands"),
    }


def required_edge(size: int = 3, tier: str = "standard") -> dict | None:
    """Per-leg hit rate needed to break even, at the quotes actually offered.

    Not at the priced multiplier alone. payoutaudit measured that the quote
    varies and cannot be predicted before placing, so the honest bar is the one
    at the worse end of that spread -- which is where a marginal entry actually
    lands about a quarter of the time.
    """
    from shared import payoutaudit

    d = payoutaudit.quote_distribution(size).get(size)
    if not d or not d.get("priced"):
        return None

    con = db.connect()
    row = con.execute(
        "SELECT COUNT(*) legs, COUNT(DISTINCT game_id) games, "
        "AVG(over_hit) rate FROM graded_legs "
        "WHERE tier = ? AND is_push = 0", (tier,)).fetchone()
    actual = row["rate"]

    def per_leg(mult):
        return (1.0 / mult) ** (1.0 / size) if mult else None

    out = {"size": size, "tier": tier, "actual": actual,
           "legs": row["legs"], "games": row["games"], "quotes": d["n"]}
    for key in ("priced", "median", "p25", "p10"):
        m = d.get(key)
        out[key] = {"mult": m, "per_leg": per_leg(m)}
        if actual is not None and out[key]["per_leg"] is not None:
            out[key]["gap"] = out[key]["per_leg"] - actual
    return out


def summary(tier: str = "standard") -> dict:
    """Everything, with a verdict that says plainly when nothing was found."""
    stats = by("stat", tier)
    leagues = by("league", tier)
    flagged = [s for s in stats if s["flagged"]]
    testable = [s for s in stats if not s["thin"]]

    if not stats:
        verdict = "nothing graded at this tier yet"
    elif not testable:
        verdict = (f"no stat has {MIN_GAMES}+ games yet -- "
                   f"{len(stats)} reported, none testable")
    elif flagged:
        verdict = (f"{len(flagged)} stat(s) deviate beyond {FLAG_Z} SE: "
                   + ", ".join(f"{s['bucket']} ({s['z']:+.1f})"
                               for s in flagged))
    else:
        worst = max(testable, key=lambda s: abs(s["z"] or 0))
        verdict = (f"no stat deviates from a coin flip "
                   f"({len(testable)} testable, largest |z| = "
                   f"{abs(worst['z']):.2f} on {worst['bucket']})")

    return {
        "tier": tier, "verdict": verdict, "by_stat": stats,
        "by_league": leagues, "flagged": len(flagged),
        "testable": len(testable),
        "required": {n: required_edge(n, tier) for n in (2, 3)},
        "min_games": MIN_GAMES, "flag_z": FLAG_Z,
        "note": ("z counts GAMES, not legs -- legs inside one game share a "
                 "pitcher and a park, and treating them as independent draws "
                 "is how one afternoon becomes a finding"),
    }
