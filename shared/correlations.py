"""Correlation measured from what actually happened, not from stat models.

WHY MEASURE IT AGAIN
--------------------
batch_pickem/corr_bets.py already estimates lift from MLB game logs: take two
players' season histories, align by date, count co-occurrences. That is a model
of correlation built from stat distributions.

The graded archive is the thing itself. 31,521 board lines with the outcome
attached and a game id on each, so "did these two legs hit together more often
than independence implies" is a self-join, not an inference. It also covers
every tier and every stat PrizePicks actually offers, including the ones no
book prices.

THE FINDING THIS PROJECT ALREADY PAID FOR
-----------------------------------------
Pair-SPECIFIC lifts do not replicate here: split-half r = 0.027. Measuring
"Judge and Soto together" on 120 shared games produces a number that is mostly
noise, and using its magnitude is how you talk yourself into a bet.

So nothing below is keyed on players. Lift is pooled by RELATIONSHIP -- same
player, same team, opposing team -- across millions of pairs, and by stat pair
only where the sample supports it. `split_half_r()` re-runs the replication
test on whatever is being used, so the finding cannot quietly rot.

WHAT IT SAYS, AS OF 6 SLATES
----------------------------
    same_player  1.470   a player's own props move together, hard
    same_team    1.064   teammates share a scoring environment
    opponent     0.996   essentially independent

That last number is the useful one: it means legs from DIFFERENT games -- and
even opposing sides of one game -- can be treated as independent, which is what
the entry builder already assumes. It is now measured rather than hoped.

WHERE STAT-PAIR DETAIL IS USABLE, AND WHERE IT IS NOT
-----------------------------------------------------
Split-half by slate date, per relationship:

    same_player   r = 0.944   n=88    REPLICATES -- use the stat-pair lift
    opponent      r = 0.570   n=209   middling, and centred on 0.967 anyway
    same_team     r = 0.221   n=200   NOISE -- pooled value only

Pooling all three gives r = 0.873, which is a trap: same_player pairs sit near
1.5 in both halves and opponent pairs near 1.0, so the ordering correlates
beautifully while saying nothing about whether any individual pair replicates.
The number only means something computed WITHIN a relationship.

So same_player uses its stat-pair lift, and everything else uses the
relationship-level pooled value. That is a refinement of this project's earlier
finding rather than a contradiction of it: lifts fail to replicate at the
PLAYER-PAIR resolution (r = 0.027) and at the same-team stat-pair resolution,
and hold only where the link is mechanical -- a player's hits and total bases
are the same event counted twice.

WHY POSITIVE LIFT HELPS AN ALL-MUST-HIT ENTRY
---------------------------------------------
Every leg must hit, so correlation raises the joint probability: when the team
scores, several hitters clear together. It also raises variance, which the
payout does not compensate. The lift is worth using in the EV, not worth
chasing on its own.
"""

from __future__ import annotations

import time

from shared import db

# The old table was keyed (rel, stat_a, stat_b) with no tier. Tier has to join
# the primary key -- without it INSERT OR REPLACE makes the standard-tier row
# overwrite the demon one and vice versa, the two silently clobbering each
# other, which is worse than the pooling it replaces. SQLite cannot add a
# column to a primary key in place.
#
# So: a new table, and an unconditional DROP of the old one. Safe because this
# is a derived cache that refresh() recomputes from graded_legs in about a
# second; nothing here is a record of anything. Dropping in the DDL keeps the
# migration idempotent and needs no connection at import time.
_SCHEMA = """
DROP TABLE IF EXISTS correlations;
CREATE TABLE IF NOT EXISTS correlations_by_tier(
    rel         TEXT NOT NULL,     -- same_player | same_team | opponent
    tier        TEXT NOT NULL,     -- 'standard' | 'demon' | 'goblin' | '*'
    stat_a      TEXT NOT NULL,     -- '*' for the relationship-level pooled row
    stat_b      TEXT NOT NULL,
    pairs       INTEGER NOT NULL,
    p_a         REAL,
    p_b         REAL,
    p_both      REAL,
    lift        REAL,
    measured_ts REAL NOT NULL,
    PRIMARY KEY(rel, tier, stat_a, stat_b)
) WITHOUT ROWID;
"""

db.register(_SCHEMA)

TABLE = "correlations_by_tier"

# LIFT IS NOT COMPARABLE ACROSS BASE RATES, so a tier is part of the key.
#
# lift = P(both) / (P(a) P(b)) is bounded above by 1 / max(P(a), P(b)). A tier
# hitting 21% can reach 4.8; one hitting 50% cannot exceed 2.0. Pooling them
# does not average two estimates of one quantity -- it mixes quantities with
# different ceilings.
#
# Measured, which is how this was found:
#
#     same_player, all tiers    1.470     366,702 pairs
#     same_player, demon only   1.904     225,918   <- 62% of the pooled sample
#     same_player, standard     1.337         787   <- what the engine BETS
#     same_player, goblin       1.173       9,692
#
# The engine restricts slips to standard tier and was multiplying their joint
# by 1.470 -- a demon statistic imported into a standard-tier bet, inflating
# the joint and therefore the EV. The same flattering direction as every other
# defect this archive has surfaced.

# The pooled-across-tiers row. Kept because it is what a mixed-tier entry would
# need, and because dropping it would silently change what old callers read.
ALL_TIERS = "*"

# Tiers worth measuring separately. A pair spanning two tiers is not counted in
# either -- it belongs to neither base rate, and inventing a bucket for it
# would be the pooling mistake again at a smaller scale.
TIERS = ("standard", "demon", "goblin")

REL_SQL = """
CASE WHEN a.player_id = b.player_id THEN 'same_player'
     WHEN a.team = b.team           THEN 'same_team'
     ELSE 'opponent' END
"""

# Below this a stat-pair lift is noise. The relationship-level rows have
# millions of pairs; the per-stat rows are what needs a floor.
MIN_PAIRS = 500

# Independence, near enough. Applying a 1.004 correction is false precision and
# invites treating any deviation as signal.
FLAT = 0.02


def _pairs_sql(by_stat: bool, extra_where: str = "") -> str:
    """The self-join. `AS` aliases belong in SELECT and never in GROUP BY."""
    # Stats are normalised to sorted order so an unordered pair is ONE row.
    # Which leg lands in `a` is decided by projection_id, which is arbitrary,
    # so without this "Home Runs x RBIs" and "RBIs x Home Runs" become two
    # rows with half the sample each and slightly different lifts -- an
    # asymmetry that is pure sampling noise dressed as a distinction.
    select = ("min(a.stat, b.stat) AS stat_a, max(a.stat, b.stat) AS stat_b,"
              if by_stat else "")
    group = ", min(a.stat, b.stat), max(a.stat, b.stat)" if by_stat else ""
    p_a = ("AVG(CASE WHEN a.stat <= b.stat THEN a.over_hit ELSE b.over_hit END)"
           if by_stat else "AVG(a.over_hit)")
    p_b = ("AVG(CASE WHEN a.stat <= b.stat THEN b.over_hit ELSE a.over_hit END)"
           if by_stat else "AVG(b.over_hit)")
    return f"""
    SELECT {REL_SQL} AS rel, {select}
           COUNT(*)                      AS pairs,
           {p_a}                         AS p_a,
           {p_b}                         AS p_b,
           AVG(a.over_hit * b.over_hit)  AS p_both
    FROM graded_legs a
    JOIN graded_legs b
      ON b.game_id = a.game_id
     AND b.projection_id > a.projection_id
    {extra_where}
    GROUP BY rel{group}
    """


def measure(by_stat: bool = False, min_pairs: int = MIN_PAIRS,
            tier: str = ALL_TIERS) -> list[dict]:
    """Lift from the archive, within one tier. Returns rows.

    `lift` is P(both hit) / (P(a) * P(b)). 1.0 is independence; above it the
    two clear together more often than chance.

    `tier` restricts BOTH legs of every pair. A cross-tier pair is excluded
    rather than assigned to one side: it has no single base rate, and lift is
    meaningless without one.
    """
    from shared import outcomestore  # noqa: F401 -- registers graded_legs

    where = ("WHERE a.is_push = 0 AND b.is_push = 0" if tier == ALL_TIERS else
             "WHERE a.is_push = 0 AND b.is_push = 0 "
             f"AND a.tier = '{tier}' AND b.tier = '{tier}'")
    rows = []
    for r in db.connect().execute(_pairs_sql(by_stat, where)):
        d = dict(r)
        if d["pairs"] < min_pairs:
            continue
        denom = (d["p_a"] or 0) * (d["p_b"] or 0)
        d["lift"] = (d["p_both"] / denom) if denom else None
        d["tier"] = tier
        d.setdefault("stat_a", "*")
        d.setdefault("stat_b", "*")
        rows.append(d)
    return rows


def refresh(by_stat: bool = False) -> int:
    """Measure and store, every tier plus the pooled row.

    The pooled row is kept because a mixed-tier entry has no single tier to
    look up. It is NOT what a standard-tier slip should use, and `lift()`
    prefers the tier-specific row precisely so that fallback is a last resort
    rather than the default it used to be.
    """
    now = time.time()
    stored = 0
    con = db.connect()
    for t in (ALL_TIERS, *TIERS):
        rows = measure(by_stat=by_stat, tier=t)
        if not rows:
            continue
        with db.write_lock:
            con.executemany(
                f"INSERT OR REPLACE INTO {TABLE} "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                [(r["rel"], t, r.get("stat_a", "*"), r.get("stat_b", "*"),
                  r["pairs"], r["p_a"], r["p_b"], r["p_both"], r["lift"], now)
                 for r in rows])
            con.commit()
        stored += len(rows)
    # The licence has to be re-measured whenever the lifts are, or a stale
    # `usable` could authorise detail the current archive no longer supports.
    # Each companion measurement rides the pass that produces what it
    # describes: replication is about STAT-PAIR lifts, stability is about
    # RELATIONSHIP lifts. Hooking both to one pass would leave one of them
    # stale exactly when the numbers it qualifies had just changed.
    if by_stat:
        refresh_replication()
    else:
        refresh_stability()
    return stored


# Relationships whose STAT-PAIR lifts survive a split-half test, and may
# therefore be used at that resolution. Measured, not assumed -- see
# split_half_r(), which recomputes it. same_team sits at r = 0.221 and is
# deliberately absent: its pooled 1.064 is real, its per-stat detail is noise.
#
# THIS SET IS NECESSARY BUT NOT SUFFICIENT. The r = 0.971 behind it was measured
# on the pooled archive, which is two thirds demons -- and split per tier it is
# a demon result:
#
#     pooled     r = +0.971   (65 stat pairs in both halves)
#     demon      r = +0.977   (55)
#     goblin     cannot test  (2 pairs)
#     standard   cannot test  (0 pairs)
#
# So for the tier the engine actually bets, stat-pair detail is UNTESTED, not
# licensed. Using it there on the strength of a demon measurement is the same
# category error as using a demon lift on a standard bet. `replicates()` gates
# on the tier's OWN result, and an untestable tier returns False -- refuse
# rather than guess, as everywhere else in this codebase.
REPLICATES = {"same_player"}
MIN_REPLICATION_R = 0.7

# Below this a split-half correlation is being computed on too few points to
# mean anything, whatever it comes out at.
MIN_REPLICATION_PAIRS = 6

_REPLICATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS correlation_replication(
    rel         TEXT NOT NULL,
    tier        TEXT NOT NULL,
    r           REAL,              -- NULL when there was nothing to correlate
    n_pairs     INTEGER NOT NULL,  -- stat pairs present in BOTH halves
    measured_ts REAL NOT NULL,
    PRIMARY KEY(rel, tier)
) WITHOUT ROWID;
"""

db.register(_REPLICATION_SCHEMA)


def replicates(rel: str, tier: str = ALL_TIERS) -> bool:
    """May stat-pair detail be used for this relationship, in this tier?

    Three conditions, all required:
      - the relationship is one whose detail has ever replicated anywhere
      - THIS TIER has its own measurement, on enough pairs to mean something
      - that measurement clears MIN_REPLICATION_R

    An unmeasured or untestable tier is False. That is the point: the default
    must be the coarser, safer number, and a licence earned on one population
    must not silently extend to another.
    """
    if rel not in REPLICATES:
        return False
    r = db.connect().execute(
        "SELECT r, n_pairs FROM correlation_replication WHERE rel=? AND tier=?",
        (rel, tier)).fetchone()
    return bool(r and r["r"] is not None
                and r["n_pairs"] >= MIN_REPLICATION_PAIRS
                and r["r"] >= MIN_REPLICATION_R)


def lift(rel: str, default: float = 1.0, tier: str = ALL_TIERS) -> float:
    """The relationship-level lift for a tier, or 1.0 if never measured.

    Falls back to the pooled row only when the tier has none of its own. That
    fallback is a last resort and not the default: pooled lift is dominated by
    demons, whose 21% base rate lets lift reach values a 50% tier cannot.
    """
    con = db.connect()
    r = con.execute(
        f"SELECT lift, pairs FROM {TABLE} "
        "WHERE rel=? AND tier=? AND stat_a='*' AND stat_b='*'",
        (rel, tier)).fetchone()
    if (not r or r["lift"] is None) and tier != ALL_TIERS:
        r = con.execute(
            f"SELECT lift, pairs FROM {TABLE} "
            "WHERE rel=? AND tier=? AND stat_a='*' AND stat_b='*'",
            (rel, ALL_TIERS)).fetchone()
    if not r or r["lift"] is None:
        return default
    # A lift within a couple of points of 1 is independence with extra steps.
    return default if abs(r["lift"] - 1.0) < FLAT else r["lift"]


def lift_for(rel: str, stat_a: str | None, stat_b: str | None,
             tier: str = ALL_TIERS) -> float:
    """The most specific lift the evidence supports for this pair.

    Stat-pair detail ONLY where it replicates. For same_team, "Hits x Runs
    = 1.22" and "Hits x Walks = 0.93" look like structure and are noise: those
    two numbers do not survive to the next three slates. Reaching for them is
    how a builder talks itself into a stack.

    Specificity is bounded by evidence in BOTH directions -- a stat-pair row
    for the right tier is preferred, but a thin one is not, and the tier's
    pooled row beats a stat-pair row measured on a different base rate.

    The licence to go to stat-pair resolution is checked for THIS TIER, not
    globally: replication was demonstrated among demons and is untested among
    standards, and a licence earned on one population does not extend to
    another.
    """
    if replicates(rel, tier) and stat_a and stat_b:
        # Stored sorted, so one lookup rather than trying both orders.
        lo, hi = sorted((stat_a, stat_b))
        r = db.connect().execute(
            f"SELECT lift, pairs FROM {TABLE} "
            "WHERE rel=? AND tier=? AND stat_a=? AND stat_b=?",
            (rel, tier, lo, hi)).fetchone()
        if r and r["lift"] is not None and r["pairs"] >= MIN_PAIRS:
            return r["lift"]
    return lift(rel, tier=tier)


def split_half_r(tier: str = ALL_TIERS) -> dict:
    """Does per-stat-pair lift replicate across halves of the archive?

    Games sorted by date and cut in two; the same stat pairs measured in each
    half and correlated. This is the test that produced r = 0.027 for
    pair-specific lifts, and re-running it is how that finding stays honest
    rather than becoming folklore.

    `tier` restricts both legs. Run per tier because the pooled r = 0.971 that
    licenses stat-pair detail is, split out, a demon result -- there are ZERO
    standard-tier same_player stat pairs with enough data to test, so for the
    tier the engine bets the licence is untested rather than earned.
    """
    from shared import outcomestore  # noqa: F401

    con = db.connect()
    dates = [r[0] for r in con.execute(
        "SELECT DISTINCT game_date FROM graded_legs ORDER BY game_date")]
    if len(dates) < 4:
        return {"r": None, "n": 0, "tier": tier,
                "why": f"needs 4+ slate dates to split; have {len(dates)}"}
    cut = dates[len(dates) // 2]
    tier_clause = ("" if tier == ALL_TIERS
                   else f" AND a.tier = '{tier}' AND b.tier = '{tier}'")

    def half(op: str) -> dict:
        out = {}
        sql = _pairs_sql(
            True,
            f"WHERE a.game_date {op} '{cut}' AND b.game_date {op} '{cut}'"
            + tier_clause)
        for r in con.execute(sql):
            denom = (r["p_a"] or 0) * (r["p_b"] or 0)
            if r["pairs"] >= MIN_PAIRS and denom:
                out[(r["rel"], r["stat_a"], r["stat_b"])] = r["p_both"] / denom
        return out

    a, b = half("<"), half(">=")
    out: dict = {"cut": cut, "tier": tier, "by_rel": {}}

    # PER RELATIONSHIP, because the pooled number is a trap: same_player pairs
    # sit near 1.5 in both halves and opponent pairs near 1.0, so the ordering
    # correlates beautifully while saying nothing about whether any individual
    # pair replicates. Pooled r was 0.873; within same_team it is 0.221.
    for rel in ("same_player", "same_team", "opponent"):
        keys = sorted(k for k in (set(a) & set(b)) if k[0] == rel)
        r = (_pearson([a[k] for k in keys], [b[k] for k in keys])
             if len(keys) >= MIN_REPLICATION_PAIRS else None)
        out["by_rel"][rel] = {
            "r": r, "n": len(keys),
            "usable": bool(r is not None and len(keys) >= MIN_REPLICATION_PAIRS
                           and r >= MIN_REPLICATION_R),
        }

    keys = sorted(set(a) & set(b))
    out["pooled_r"] = (_pearson([a[k] for k in keys], [b[k] for k in keys])
                       if len(keys) >= 10 else None)
    out["pooled_n"] = len(keys)
    out["note"] = ("pooled_r is inflated by between-relationship variance; "
                   "read by_rel")
    return out


def refresh_replication(tiers=(ALL_TIERS, *TIERS)) -> int:
    """Re-run the split-half test per tier and STORE it.

    Stored rather than recomputed on demand because `lift_for` consults it on
    every pair of every candidate slip, and because a licence to use finer
    detail should be a recorded measurement with a date on it -- not something
    a hot path re-derives and could quietly re-derive differently.
    """
    now = time.time()
    rows = []
    for t in tiers:
        res = split_half_r(tier=t)
        for rel, d in (res.get("by_rel") or {}).items():
            rows.append((rel, t, d["r"], d["n"], now))
    if not rows:
        return 0
    con = db.connect()
    with db.write_lock:
        con.executemany(
            "INSERT OR REPLACE INTO correlation_replication "
            "VALUES(?,?,?,?,?)", rows)
        con.commit()
    return len(rows)


_STABILITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS correlation_stability(
    rel         TEXT NOT NULL,
    tier        TEXT NOT NULL,
    half_a      REAL,              -- lift measured on the earlier slates
    half_b      REAL,              -- ...and on the later ones
    pairs_a     INTEGER NOT NULL,
    pairs_b     INTEGER NOT NULL,
    measured_ts REAL NOT NULL,
    PRIMARY KEY(rel, tier)
) WITHOUT ROWID;
"""

db.register(_STABILITY_SCHEMA)

# A half needs at least this many pairs before its lift is worth comparing.
MIN_STABILITY_PAIRS = 200


def refresh_stability(tiers=(ALL_TIERS, *TIERS)) -> int:
    """Measure the RELATIONSHIP-level lift in each half of the archive.

    iteration 9 gated stat-pair detail on a split-half test. Nothing ever
    tested the coarse relationship lift -- and for standard tier that is the
    number in use, because the finer one is refused. So the multiplier applied
    to every stacked slip had never been measured twice.

    It does hold, which is the answer that makes the test worth keeping rather
    than the one that makes it exciting:

        standard same_player   1.3552 -> 1.3146
        standard same_team     1.0298 -> 1.0742
        standard opponent      0.9823 -> 1.0570   (flips around 1.0)

    opponent flipping sign about independence in every tier is FLAT earning
    its keep: it is noise centred on 1.0, and FLAT=0.02 flattens it to exactly
    1.0 rather than letting a 1.057 half become a correction.

    Stored, not asserted. same_team at 1.03 in one half sits barely clear of
    the FLAT floor, so the honest presentation is both halves beside the
    pooled figure, letting a reader see how much of the stacked shape's edge
    is precision they do not have.
    """
    from shared import outcomestore  # noqa: F401

    con = db.connect()
    dates = [r[0] for r in con.execute(
        "SELECT DISTINCT game_date FROM graded_legs "
        "WHERE game_date IS NOT NULL ORDER BY game_date")]
    if len(dates) < 4:
        return 0
    mid = len(dates) // 2
    halves = (dates[:mid], dates[mid:])

    now, rows = time.time(), []
    for tier in tiers:
        measured: dict[str, list] = {}
        for idx, half in enumerate(halves):
            marks = ",".join("?" * len(half))
            where = (f"WHERE a.is_push = 0 AND b.is_push = 0 "
                     f"AND a.game_date IN ({marks})"
                     + ("" if tier == ALL_TIERS
                        else f" AND a.tier = '{tier}' AND b.tier = '{tier}'"))
            for r in con.execute(_pairs_sql(False, where), half):
                slot = measured.setdefault(r["rel"], [(None, 0), (None, 0)])
                denom = (r["p_a"] or 0) * (r["p_b"] or 0)
                slot[idx] = ((r["p_both"] / denom) if denom else None,
                             r["pairs"])
        for rel, ((a, na), (b, nb)) in measured.items():
            rows.append((rel, tier, a, b, na, nb, now))

    if rows:
        with db.write_lock:
            con.executemany(
                "INSERT OR REPLACE INTO correlation_stability "
                "VALUES(?,?,?,?,?,?,?)", rows)
            con.commit()
    return len(rows)


def stability(rel: str, tier: str = ALL_TIERS) -> dict | None:
    """The two half-measurements of a relationship lift, if both are usable."""
    r = db.connect().execute(
        "SELECT * FROM correlation_stability WHERE rel=? AND tier=?",
        (rel, tier)).fetchone()
    if not r or r["half_a"] is None or r["half_b"] is None:
        return None
    thin = min(r["pairs_a"], r["pairs_b"]) < MIN_STABILITY_PAIRS
    return {
        "rel": rel, "tier": tier,
        "half_a": r["half_a"], "half_b": r["half_b"],
        "pairs_a": r["pairs_a"], "pairs_b": r["pairs_b"],
        "thin": thin,
        # Both halves on the same side of independence. The question a
        # single pooled lift cannot answer.
        "same_side": (r["half_a"] - 1.0) * (r["half_b"] - 1.0) > 0,
        "spread": abs(r["half_b"] - r["half_a"]),
    }


def replication_table() -> list[dict]:
    """Every stored replication result, for the page and the doctor."""
    return [dict(r) for r in db.connect().execute(
        "SELECT rel, tier, r, n_pairs, measured_ts FROM correlation_replication "
        "ORDER BY rel, tier")]


def _pearson(x, y) -> float | None:
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    dx = sum((a - mx) ** 2 for a in x) ** 0.5
    dy = sum((b - my) ** 2 for b in y) ** 0.5
    return (num / (dx * dy)) if dx and dy else None


def joint(legs: list[dict]) -> dict:
    """Joint probability of an all-must-hit entry, correlation included.

    Independence gives the product. Each correlated PAIR multiplies it by that
    relationship's lift -- a pairwise approximation, because measuring a true
    three-way joint needs orders of magnitude more data than six slates hold.

    The approximation errs HIGH on positively correlated legs, so it is capped
    (see MAX_LIFT_BOOST): an entry builder that overstates its own joint is
    talking itself into a bet, which is the failure this whole archive exists
    to prevent.

    THE LIFT IS LOOKED UP FOR THE PAIR'S OWN TIER. Both legs must share it --
    a cross-tier pair has no single base rate, and lift without one is not a
    quantity. Such a pair falls back to the pooled row, which is the honest
    answer for a bet that spans two populations.
    """
    p = 1.0
    for leg in legs:
        p *= float(leg.get("prob") or 0.0)
    if p <= 0 or len(legs) < 2:
        return {"independent": p, "joint": p, "boost": 1.0, "pairs": []}

    pairs = []
    boost = 1.0
    for i in range(len(legs)):
        for j in range(i + 1, len(legs)):
            rel = relationship(legs[i], legs[j])
            tier = _pair_tier(legs[i], legs[j])
            L = lift_for(rel, legs[i].get("stat"), legs[j].get("stat"),
                         tier=tier)
            if abs(L - 1.0) < FLAT:
                continue
            pairs.append({"a": legs[i].get("player"), "b": legs[j].get("player"),
                          "rel": rel, "tier": tier, "lift": round(L, 3)})
            boost *= L
    boost = min(boost, MAX_LIFT_BOOST)
    return {"independent": p, "joint": min(p * boost, 1.0),
            "boost": round(boost, 3), "pairs": pairs}


def _pair_tier(a: dict, b: dict) -> str:
    """The tier both legs share, or ALL_TIERS when they do not share one."""
    ta = (a.get("tier") or a.get("odds_type") or "standard")
    tb = (b.get("tier") or b.get("odds_type") or "standard")
    return ta if ta == tb and ta in TIERS else ALL_TIERS


# A pairwise product overstates the true multi-way joint, and the error grows
# with entry size. 1.35 is roughly two same-team pairs' worth; beyond that the
# approximation is doing more asserting than measuring.
MAX_LIFT_BOOST = 1.35


# Returned when two legs cannot be shown to share a game. Not a measured
# relationship -- there is no cross-game row in the table, because there is
# nothing to measure: different games ARE independent.
INDEPENDENT = "independent"


def relationship(a: dict, b: dict) -> str:
    """How two legs of one entry relate, for pricing their joint.

    "opponent" MEANS OPPOSING SIDES OF ONE GAME, and only that. Every measured
    pair comes from the self-join in _pairs_sql, which carries
    `ON b.game_id = a.game_id` -- so the 1.07 sitting in that row is a
    same-game number.

    This used to return "opponent" for ANY pair that was not same-player or
    same-team, including two players in different games. joint() then applied
    a same-game lift to legs that are genuinely independent, and the error
    compounds per pair. Measured on a three-leg spread -- which
    batch_pickem/recommendations.py's _pick_spread builds to be "uncorrelated
    by construction" -- the joint went 0.216 -> 0.267 and the reported EV
    +29.6% -> +60.3%. An entry builder that overstates its own joint is
    talking itself into a bet, which is the failure this module's own
    docstring names.

    So a pair is only "opponent" when both legs carry a game_id and it is the
    SAME one. board.game_id is populated for MLB only (2,086 of 54,033 rows),
    so for every other league this answers INDEPENDENT -- which is the honest
    answer when the question cannot be asked, and the safe side of the error.
    """
    if a.get("player_id") and a.get("player_id") == b.get("player_id"):
        return "same_player"
    if a.get("player") and a.get("player") == b.get("player"):
        return "same_player"
    if a.get("team") and a.get("team") == b.get("team"):
        return "same_team"

    ga, gb = a.get("game_id"), b.get("game_id")
    if ga and gb and ga == gb:
        return "opponent"
    return INDEPENDENT


def stats(tier: str = "standard") -> dict:
    """Relationship-level lifts, for ONE tier.

    Defaults to standard because that is what the entry builder bets. Asking
    for the pooled row means asking a question about a mixture, and the answer
    is dominated by demons.
    """
    con = db.connect()
    rows = {r["rel"]: dict(r) for r in con.execute(
        f"SELECT * FROM {TABLE} WHERE tier=? AND stat_a='*' AND stat_b='*'",
        (tier,))}
    by_tier = {}
    for r in con.execute(
            f"SELECT tier, rel, lift, pairs FROM {TABLE} "
            "WHERE stat_a='*' AND stat_b='*' ORDER BY tier, rel"):
        by_tier.setdefault(r["tier"], {})[r["rel"]] = {
            "lift": round(r["lift"], 4) if r["lift"] is not None else None,
            "pairs": r["pairs"]}
    return {"measured": len(rows), "tier": tier,
            "lifts": {k: round(v["lift"], 4) for k, v in rows.items()
                      if v["lift"] is not None},
            "pairs": {k: v["pairs"] for k, v in rows.items()},
            # Each lift measured twice. The pooled figure alone cannot say
            # whether a 1.05 is a small real effect or a wobble around 1.0.
            "stability": {rel: stability(rel, tier)
                          for rel in ("same_player", "same_team", "opponent")},
            # Shown side by side because the spread between them IS the point:
            # lift is base-rate dependent, so these are not four estimates of
            # one number.
            "by_tier": by_tier,
            "note": ("lift is bounded by 1/max(p_a,p_b), so a low-base-rate "
                     "tier reaches values a high one cannot -- these are not "
                     "comparable across tiers"),
            }


# ---------------------------------------------------------------------------
# FOOTBALL STACKS: role pairs, per league
# ---------------------------------------------------------------------------
#
# The relationship lifts above pool every league, and "same_team 1.06" is an
# average of pairs that behave nothing alike in football. Measured 2026-10-15
# on standard legs, same team, split by game date:
#
#   QB x receiver, NFL (75 games)   over-over 1.12 (1.16 / 1.09)
#                                    under-under 1.15 (1.15 / 1.13)
#   QB x receiver, CFB (150 games)  over-over 1.15 (1.15 / 1.14)
#                                    under-under 1.17 (1.19 / 1.14)
#   receiving x rushing, NFL         over-over 0.94 (0.93 / 0.95)
#
# A quarterback's yards are his receivers' yards, so the stack is mechanical,
# not a sampled coincidence -- which is why it replicates where pair-SPECIFIC
# lifts (split-half r = 0.027) do not. Teammates who are not on the same
# completion compete for touches, and come out slightly negative.
#
# MEASURED, NOT PRICED. Nothing in the entry builder reads this yet; changing
# what the 17:00 report recommends is a person's decision. What would inform
# it is the forward record below (football_forward, `--football --forward`).

FOOTBALL_LEAGUES = ("NFL", "CFB")
FOOTBALL_ROLES = {
    "qb": ("pass yards", "pass attempts", "pass completions", "pass tds",
           "pass+rush yds"),
    "receiving": ("receiving yards", "receptions", "longest reception",
                  "rec targets", "rec tds"),
    "rushing": ("rush yards", "rush attempts", "longest rush", "rush tds"),
}
STACK_MIN_GAMES = 30

# THE FORWARD RECORD (FINDINGS §9). The role lifts above were measured at
# 2026-10-15 00:42 (commit d773cd9) on every football leg graded by then --
# NFL through game_date 2026-10-12, CFB through 2026-10-13. A game dated after
# FORWARD_AFTER was not in that measurement, so its pairs are an out-of-sample
# test of it. Keyed by game_date rather than graded_ts because a rebuild of
# graded_legs re-stamps graded_ts and would leak in-sample games forward.
# (NFL 2026-10-13 was graded after the measurement but sits on the cutoff, so
# it counts as neither -- one game given up for a single, simple boundary.)
FORWARD_AFTER = "2026-10-13"
# What the forward record is tested AGAINST: the 2026-10-15 in-sample lifts,
# frozen here because re-running football_stacks() later folds forward games
# into the in-sample number and the comparison quietly stops being one.
MEASURED_2026_10_15 = {
    ("NFL", ("qb", "receiving")): (1.127, 1.148),
    ("CFB", ("qb", "receiving")): (1.153, 1.170),
    ("NFL", ("qb", "rushing")): (0.929, 0.935),
    ("CFB", ("qb", "rushing")): (0.930, 0.941),
    ("NFL", ("receiving", "rushing")): (0.970, 0.971),
}


def football_role(stat: str | None) -> str | None:
    s = (stat or "").strip().lower()
    for role, stats_ in FOOTBALL_ROLES.items():
        if s in stats_:
            return role
    return None


def football_stacks(league: str, tier: str = "standard",
                    min_games: int = STACK_MIN_GAMES,
                    after: str | None = None) -> list[dict]:
    """Same-team lift by role pair (qb x receiving, receiving x rushing, ...).

    Both directions, because a stack is bet as two overs OR two unders and the
    two lifts are separate measurements. Split by game date into halves; a
    row `replicates` only when both halves sit on the same side of 1 by more
    than FLAT. Samples are counted in GAMES, the unit legs share an outcome in.

    `after` keeps only games dated after it (see FORWARD_AFTER). A sample on
    a single date has no halves: its row carries halves of None and
    replicates False rather than being dropped.
    """
    con = db.connect()
    rows = con.execute(
        """SELECT a.game_id, a.game_date, a.stat, b.stat, a.over_hit, b.over_hit
           FROM graded_legs a
           JOIN graded_legs b
             ON b.game_id = a.game_id AND b.projection_id > a.projection_id
           WHERE a.league = ? AND b.league = ?
             AND a.tier = ? AND b.tier = ?
             AND a.is_push = 0 AND b.is_push = 0
             AND a.player_id IS NOT NULL AND a.player_id != b.player_id
             AND a.team IS NOT NULL AND a.team = b.team
             AND (? IS NULL OR a.game_date > ?)""",
        (league, league, tier, tier, after, after)).fetchall()
    by: dict[tuple, list] = {}
    for gid, gdate, sa, sb, ha, hb in rows:
        ra, rb = football_role(sa), football_role(sb)
        if not ra or not rb:
            continue
        by.setdefault(tuple(sorted((ra, rb))), []).append((gid, gdate, ha, hb))

    def lifts(xs):
        n = len(xs)
        pa = sum(x[2] for x in xs) / n
        pb = sum(x[3] for x in xs) / n
        over = sum(x[2] * x[3] for x in xs) / n
        under = sum((1 - x[2]) * (1 - x[3]) for x in xs) / n
        lo = over / (pa * pb) if pa * pb else None
        lu = under / ((1 - pa) * (1 - pb)) if (1 - pa) * (1 - pb) else None
        return lo, lu

    out = []
    for pair, xs in by.items():
        games = len({x[0] for x in xs})
        if games < min_games:
            continue
        dates = sorted({x[1] for x in xs})
        mid = dates[len(dates) // 2]
        h1 = [x for x in xs if x[1] < mid]
        h2 = [x for x in xs if x[1] >= mid]
        lo, lu = lifts(xs)
        if h1 and h2:
            (o1, u1), (o2, u2) = lifts(h1), lifts(h2)
        else:
            o1 = u1 = o2 = u2 = None

        def same_side(a, b):
            return (a is not None and b is not None
                    and ((a - 1 > FLAT and b - 1 > FLAT)
                         or (1 - a > FLAT and 1 - b > FLAT)))
        out.append({"league": league, "tier": tier, "pair": pair,
                    "pairs": len(xs), "games": games,
                    "lift_over": lo, "lift_under": lu,
                    "halves_over": (o1, o2), "halves_under": (u1, u2),
                    "replicates_over": same_side(o1, o2),
                    "replicates_under": same_side(u1, u2)})
    return sorted(out, key=lambda r: -r["games"])


def _print_football_stacks() -> None:
    for lg in FOOTBALL_LEAGUES:
        print(f"\n{lg} standard, same team, by role pair:")
        for r in football_stacks(lg):
            fmt = lambda v: "-" if v is None else f"{v:.3f}"
            print(f"  {' x '.join(r['pair']):22} games {r['games']:4} "
                  f"over {fmt(r['lift_over'])} ({fmt(r['halves_over'][0])}/"
                  f"{fmt(r['halves_over'][1])}){' *' if r['replicates_over'] else ''}  "
                  f"under {fmt(r['lift_under'])} ({fmt(r['halves_under'][0])}/"
                  f"{fmt(r['halves_under'][1])}){' *' if r['replicates_under'] else ''}")
    print("\n* = both halves on the same side of 1 by more than FLAT")


def football_forward(tier: str = "standard") -> list[dict]:
    """Role-pair lifts on games after FORWARD_AFTER, beside the frozen
    in-sample lifts they test. Every pair with a measured prior is listed,
    including those with no forward games yet, so a thin record shows as thin
    rather than as absent."""
    out = []
    for lg in FOOTBALL_LEAGUES:
        got = {r["pair"]: r for r in football_stacks(lg, tier, min_games=1,
                                                     after=FORWARD_AFTER)}
        for (league, pair), (mo, mu) in MEASURED_2026_10_15.items():
            if league != lg:
                continue
            r = got.get(pair, {})
            out.append({"league": lg, "pair": pair,
                        "games": r.get("games", 0), "pairs": r.get("pairs", 0),
                        "lift_over": r.get("lift_over"),
                        "lift_under": r.get("lift_under"),
                        "measured_over": mo, "measured_under": mu})
    return out


def _print_football_forward() -> None:
    fmt = lambda v: "   -" if v is None else f"{v:.3f}"
    print(f"Football stacks, FORWARD record: standard, same team, games after "
          f"{FORWARD_AFTER}\n(beside the in-sample lift measured 2026-10-15; "
          f"count GAMES, not pairs)\n")
    print(f"  {'league':6} {'role pair':22} {'games':>5} {'pairs':>6}   "
          f"over fwd / measured   under fwd / measured")
    for r in football_forward():
        print(f"  {r['league']:6} {' x '.join(r['pair']):22} {r['games']:5} "
              f"{r['pairs']:6}   {fmt(r['lift_over'])} / {r['measured_over']:.3f}"
              f"          {fmt(r['lift_under'])} / {r['measured_under']:.3f}")


if __name__ == "__main__":
    import sys as _sys
    if "--football" in _sys.argv and "--forward" in _sys.argv:
        _print_football_forward()
    elif "--football" in _sys.argv:
        _print_football_stacks()
