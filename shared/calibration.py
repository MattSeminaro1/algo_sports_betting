"""Is the book's number right, and does disagreeing with PrizePicks pay?

This is the analytics spine of the whole thesis. The system bets when the book
consensus disagrees with the PrizePicks line, so two questions decide whether
any of it works:

    calibration   when the books say 60%, does it happen 60% of the time?
    the edge test when they disagree with the line, does their side win?

WHY EVERYTHING HERE COUNTS GAMES, NOT LEGS
------------------------------------------
This project has twice been misled by a number computed on a big-looking pile
of legs that came from almost no games. A calibration gap of 14 to 36 points
was once reported off 112 legs -- all from ONE game. Legs inside a game share
a pitcher, a park, a weather front and a game script, so their outcomes move
together and 112 of them is nearer to one observation than a hundred.

So `n` in this module means GAMES everywhere, MIN_GAMES gates every claim, and
below it the functions return their numbers labelled `trusted: False` with the
count of what is still needed. A calibration table that renders confidently off
four games is worse than no calibration table, because someone will act on it.

WHY line_match MATTERS
----------------------
A devigged probability is a probability AT ITS OWN LINE. A book's p(over 1.5)
says nothing about a PrizePicks line of 0.5. Only line_match=1 rows can be
compared, and filtering to them is not optional -- it is the difference between
a measurement and a category error.
"""

from __future__ import annotations

# Imported for its side effect, not its names: every query here reads
# v_closing_lines, and `views` is what registers that view along with the
# closing_lines / outcomes / games tables underneath it. Without this the
# module works only when something else happened to import views first, which
# is a dependency by luck.
from shared import db, views  # noqa: F401

# Slates, not legs. Matches run.measure so the two cannot disagree about what
# counts as enough evidence.
MIN_GAMES = 30

# WHICH TIER'S LINES, because pooling them answers a different question than
# the one the engine needs.
#
# The recommendation engine prices STANDARD legs off book probabilities, so
# "is the book right about the lines I bet" has to be measured on standard
# lines. Pooled, the sample is 72% demon:
#
#     demon      303 legs   book 0.262   actual 0.205
#     goblin      93        book 0.588   actual 0.495
#     standard    24        book 0.505   actual 0.250
#
# A headline gap computed over that is a demon result wearing a general label
# -- the fourth time this archive has produced one. It is also not merely a
# mixture: line_match selects a peculiar subset per tier. A demon line that
# happens to equal the book's line is a demon PrizePicks chose not to make
# hard, which is not a random demon.
ALL_TIERS = "*"
TIERS = ("standard", "demon", "goblin")


def _base(tier: str = ALL_TIERS) -> str:
    """The join every function here reads, scoped to one tier."""
    clause = "" if tier == ALL_TIERS else f" AND pp_tier = '{tier}'"
    return f"""
    FROM v_closing_lines
    WHERE line_match = 1 AND fair_prob_over IS NOT NULL
      AND value IS NOT NULL{clause}
    """


# Kept for the pooled case, which `coverage` still reports so the shortfall in
# any one tier can be read against the total.
_BASE = _base()


def coverage(tier: str = ALL_TIERS) -> dict:
    """How much comparable data exists, and -- when little -- why.

    The 'why' is the point. Closing lines are frozen at first pitch and results
    arrive after, so the two sides of this join are naturally offset by about a
    day; an empty result usually means the archive is young or a slate has not
    graded yet, NOT that anything is broken. Saying which is the difference
    between a diagnosis and a shrug.
    """
    con = db.connect()
    r = con.execute(f"""
        SELECT COUNT(*) legs, COUNT(DISTINCT game_id) games,
               MIN(game_date) first, MAX(game_date) last
        {_base(tier)}""").fetchone()
    allrows = con.execute("""
        SELECT COUNT(*) legs, COUNT(DISTINCT game_id) games,
               SUM(line_match) matched
        FROM v_closing_lines""").fetchone()
    cl = con.execute("""
        SELECT COUNT(*) n, MIN(date(commence_time)) first,
               MAX(date(commence_time)) last FROM closing_lines""").fetchone()
    gl = con.execute("""
        SELECT COUNT(*) n, MIN(game_date) first, MAX(game_date) last
        FROM graded_legs""").fetchone()
    games = r["games"] or 0
    return {
        "legs": r["legs"] or 0, "games": games,
        "first": r["first"], "last": r["last"],
        "joined_legs": allrows["legs"] or 0,
        "line_matched": allrows["matched"] or 0,
        "min_games": MIN_GAMES,
        "trusted": games >= MIN_GAMES,
        "games_needed": max(0, MIN_GAMES - games),
        "closing_lines": {"n": cl["n"] or 0, "first": cl["first"],
                          "last": cl["last"]},
        "graded_legs": {"n": gl["n"] or 0, "first": gl["first"],
                        "last": gl["last"]},
        "why": _why(games, cl, gl),
    }


def _why(games: int, cl, gl) -> str:
    if games >= MIN_GAMES:
        return (f"{games} games of line-matched history -- enough to read the "
                f"numbers below as measurements.")
    # Overlap first. If ANY game has both sides then they are meeting, and
    # describing the shortfall beats diagnosing an emptiness that is not there.
    # Checked before the empty-side branches because the join reads `outcomes`
    # while the branch below reads `graded_legs`, which additionally requires a
    # board row -- so "nothing is graded" can be false while legs exist.
    if games:
        return (
            f"{games} game(s) have both a closing line and a settled result -- "
            f"{MIN_GAMES - games} short. Closing lines run {cl['first']} to "
            f"{cl['last']} and graded results run {gl['first']} to "
            f"{gl['last']}; the two are offset because lines freeze at first "
            f"pitch and results land after, so the overlap grows by roughly a "
            f"slate a day.")
    if not (cl["n"] or 0):
        return ("No closing lines captured yet. They are frozen at first pitch "
                "by run.settle_outcomes, so this fills in after the next slate "
                "starts.")
    if not (gl["n"] or 0):
        return ("Closing lines exist but nothing is graded, so there is no "
                "outcome to compare them to yet.")
    return (
        f"Closing lines run {cl['first']} to {cl['last']} and graded results "
        f"run {gl['first']} to {gl['last']}, and NO game has both. Lines "
        f"freeze at first pitch and results land after, so a one-slate offset "
        f"is normal and closes overnight; a persistent zero here means the "
        f"two are keyed differently and nothing downstream can be measured.")


def buckets(width: float = 0.1, tier: str = ALL_TIERS) -> list[dict]:
    """Predicted probability against observed rate, in bands.

    `n` is games. `legs` is shown beside it precisely so the gap between the
    two is visible: a row reading 400 legs and 3 games is a row to ignore.
    """
    step = max(1, int(round(1 / width)))
    return [dict(r) for r in db.connect().execute(f"""
        SELECT CAST(fair_prob_over * ? AS INT) / (? * 1.0) AS band,
               COUNT(*)                     AS legs,
               COUNT(DISTINCT game_id)      AS n,
               ROUND(AVG(fair_prob_over), 4) AS predicted,
               ROUND(AVG(over_hit), 4)       AS observed,
               ROUND(AVG(over_hit) - AVG(fair_prob_over), 4) AS gap
        {_base(tier)}
        GROUP BY band ORDER BY band""", (step, step))]


def edge_test(tier: str = ALL_TIERS) -> list[dict]:
    """When the books disagree with the line, does their side land?

    The thesis in one table. `book_side_hit` is the rate at which the side the
    consensus favoured beat the PrizePicks line.

    THE TRAP IN THIS TABLE
    `book_side_hit` RISING with disagreement is mechanical and means nothing on
    its own. A book 20 points off 0.5 is saying the leg is near-certain, so of
    course its side lands ~85% of the time -- that is the definition of the
    band, not a discovery. Reading the gradient as evidence of edge is the same
    error as reading a calibration gap off four games.

    The number that carries information is `excess`: observed rate minus what
    the book itself predicted. Zero excess in every band means the books are
    calibrated and disagreement is priced -- there is no edge, only agreement
    about who is likely to win. Betting needs excess, and it needs to clear the
    payout's break-even, not 50%.
    """
    return [dict(r) for r in db.connect().execute(f"""
        SELECT CASE
                 WHEN ABS(fair_prob_over - 0.5) < 0.02 THEN 'under 2%'
                 WHEN ABS(fair_prob_over - 0.5) < 0.05 THEN '2-5%'
                 WHEN ABS(fair_prob_over - 0.5) < 0.10 THEN '5-10%'
                 WHEN ABS(fair_prob_over - 0.5) < 0.20 THEN '10-20%'
                 ELSE                                       'over 20%'
               END AS disagreement,
               MIN(ABS(fair_prob_over - 0.5))          AS sort_key,
               COUNT(*)                                AS legs,
               COUNT(DISTINCT game_id)                 AS n,
               ROUND(AVG(CASE WHEN fair_prob_over > 0.5 THEN over_hit
                              ELSE 1 - over_hit END), 4) AS book_side_hit,
               -- What the book PREDICTED its own side would do. Subtracting it
               -- removes the mechanical part of the gradient above.
               ROUND(AVG(CASE WHEN fair_prob_over > 0.5 THEN fair_prob_over
                              ELSE 1 - fair_prob_over END), 4) AS book_said,
               ROUND(AVG(CASE WHEN fair_prob_over > 0.5 THEN over_hit
                              ELSE 1 - over_hit END)
                     - AVG(CASE WHEN fair_prob_over > 0.5 THEN fair_prob_over
                                ELSE 1 - fair_prob_over END), 4) AS excess
        {_base(tier)}
        GROUP BY disagreement ORDER BY sort_key""")]


def by(dimension: str, tier: str = ALL_TIERS) -> list[dict]:
    """Calibration split by league or stat. Games, again, not legs."""
    col = {"league": "league", "stat": "stat_key"}.get(dimension)
    if not col:
        return []
    # v_closing_lines carries stat_key but not league; the league lives on the
    # game id's prefix, which is stable by construction.
    expr = ("substr(game_id, 1, instr(game_id, ':') - 1)"
            if col == "league" else col)
    return [dict(r) for r in db.connect().execute(f"""
        SELECT {expr}                        AS bucket,
               COUNT(*)                      AS legs,
               COUNT(DISTINCT game_id)       AS n,
               ROUND(AVG(fair_prob_over), 4) AS predicted,
               ROUND(AVG(over_hit), 4)       AS observed,
               ROUND(AVG(over_hit) - AVG(fair_prob_over), 4) AS gap
        {_base(tier)}
        GROUP BY bucket ORDER BY legs DESC""")]


def by_tier() -> list[dict]:
    """Sample size and gap per tier, so the mixture is visible at a glance.

    The row that matters is standard: it is what the engine prices off book
    probabilities, and it is 6% of the pooled sample.
    """
    rows = []
    for t in TIERS:
        cov = coverage(t)
        bs = buckets(tier=t)
        legs = sum(b["legs"] for b in bs)
        rows.append({
            "tier": t, "legs": cov["legs"], "games": cov["games"],
            "trusted": cov["trusted"],
            "gap": (sum(b["gap"] * b["legs"] for b in bs) / legs
                    if legs else None),
        })
    return rows


def summary(tier: str = "standard") -> dict:
    """Everything, with a verdict that refuses to overclaim.

    The `trusted` flag is the contract: a consumer that renders `gap` without
    checking it will eventually publish a 20-point calibration error measured
    on a single afternoon.

    Defaults to STANDARD, not pooled. The engine prices standard legs off book
    probabilities, so that is the population whose calibration decides whether
    the pricing works; pooled, the sample is 72% demon and the answer would be
    about lines nothing bets.
    """
    cov = coverage(tier)
    out = {
        **cov,
        "tier": tier,
        "buckets": buckets(tier=tier),
        "edge": edge_test(tier=tier),
        "by_league": by("league", tier=tier),
        "by_stat": by("stat", tier=tier),
        # Every tier beside it, because the SPREAD is what shows that a pooled
        # figure would have been a demon figure.
        "by_tier": by_tier(),
    }
    # ALL_TIERS is "*", which is a fine key and terrible prose.
    label = "pooled" if tier == ALL_TIERS else tier
    if not cov["legs"]:
        out["verdict"] = f"nothing to compare yet at {label} tier"
        return out
    if not cov["trusted"]:
        out["verdict"] = (
            f"descriptive only -- {cov['legs']} {label} leg(s) across "
            f"{cov['games']} game(s), needs {MIN_GAMES}")
        return out

    # Weighted by legs within the trusted set: the games gate has already been
    # cleared, so the question is now how far off the books are on average.
    tot = sum(b["legs"] for b in out["buckets"]) or 1
    bias = sum(b["gap"] * b["legs"] for b in out["buckets"]) / tot
    out["bias"] = bias
    out["verdict"] = ("books are well calibrated here"
                      if abs(bias) < 0.02 else
                      f"books run {abs(bias):.1%} "
                      f"{'high' if bias < 0 else 'low'} on overs")
    return out
