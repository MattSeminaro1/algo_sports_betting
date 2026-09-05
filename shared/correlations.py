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

_SCHEMA = """
CREATE TABLE IF NOT EXISTS correlations(
    rel         TEXT NOT NULL,     -- same_player | same_team | opponent
    stat_a      TEXT NOT NULL,     -- '*' for the relationship-level pooled row
    stat_b      TEXT NOT NULL,
    pairs       INTEGER NOT NULL,
    p_a         REAL,
    p_b         REAL,
    p_both      REAL,
    lift        REAL,
    measured_ts REAL NOT NULL,
    PRIMARY KEY(rel, stat_a, stat_b)
) WITHOUT ROWID;
"""

db.register(_SCHEMA)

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


def measure(by_stat: bool = False, min_pairs: int = MIN_PAIRS) -> list[dict]:
    """Pooled lift from the archive. Returns rows, newest measurement wins.

    `lift` is P(both hit) / (P(a) * P(b)). 1.0 is independence; above it the
    two clear together more often than chance.
    """
    from shared import outcomestore  # noqa: F401 -- registers graded_legs

    rows = []
    for r in db.connect().execute(_pairs_sql(by_stat)):
        d = dict(r)
        if d["pairs"] < min_pairs:
            continue
        denom = (d["p_a"] or 0) * (d["p_b"] or 0)
        d["lift"] = (d["p_both"] / denom) if denom else None
        d.setdefault("stat_a", "*")
        d.setdefault("stat_b", "*")
        rows.append(d)
    return rows


def refresh(by_stat: bool = False) -> int:
    """Measure and store. Cheap enough to run after each settlement."""
    rows = measure(by_stat=by_stat)
    if not rows:
        return 0
    now = time.time()
    con = db.connect()
    with db.write_lock:
        con.executemany(
            "INSERT OR REPLACE INTO correlations VALUES(?,?,?,?,?,?,?,?,?)",
            [(r["rel"], r.get("stat_a", "*"), r.get("stat_b", "*"),
              r["pairs"], r["p_a"], r["p_b"], r["p_both"], r["lift"], now)
             for r in rows])
        con.commit()
    return len(rows)


# Relationships whose STAT-PAIR lifts survive a split-half test, and may
# therefore be used at that resolution. Measured, not assumed -- see
# split_half_r(), which recomputes it. same_team sits at r = 0.221 and is
# deliberately absent: its pooled 1.064 is real, its per-stat detail is noise.
REPLICATES = {"same_player"}
MIN_REPLICATION_R = 0.7


def lift(rel: str, default: float = 1.0) -> float:
    """The relationship-level pooled lift, or 1.0 if never measured."""
    r = db.connect().execute(
        "SELECT lift, pairs FROM correlations "
        "WHERE rel=? AND stat_a='*' AND stat_b='*'", (rel,)).fetchone()
    if not r or r["lift"] is None:
        return default
    # A lift within a couple of points of 1 is independence with extra steps.
    return default if abs(r["lift"] - 1.0) < FLAT else r["lift"]


def lift_for(rel: str, stat_a: str | None, stat_b: str | None) -> float:
    """The most specific lift the evidence supports for this pair.

    Stat-pair detail ONLY where it replicates. For same_team, "Hits x Runs
    = 1.22" and "Hits x Walks = 0.93" look like structure and are noise: those
    two numbers do not survive to the next three slates. Reaching for them is
    how a builder talks itself into a stack.
    """
    if rel in REPLICATES and stat_a and stat_b:
        # Stored sorted, so one lookup rather than trying both orders.
        lo, hi = sorted((stat_a, stat_b))
        r = db.connect().execute(
            "SELECT lift, pairs FROM correlations "
            "WHERE rel=? AND stat_a=? AND stat_b=?", (rel, lo, hi)).fetchone()
        if r and r["lift"] is not None and r["pairs"] >= MIN_PAIRS:
            return r["lift"]
    return lift(rel)


def split_half_r() -> dict:
    """Does per-stat-pair lift replicate across halves of the archive?

    Games sorted by date and cut in two; the same stat pairs measured in each
    half and correlated. This is the test that produced r = 0.027 for
    pair-specific lifts, and re-running it is how that finding stays honest
    rather than becoming folklore.
    """
    from shared import outcomestore  # noqa: F401

    con = db.connect()
    dates = [r[0] for r in con.execute(
        "SELECT DISTINCT game_date FROM graded_legs ORDER BY game_date")]
    if len(dates) < 4:
        return {"r": None, "n": 0,
                "why": f"needs 4+ slate dates to split; have {len(dates)}"}
    cut = dates[len(dates) // 2]

    def half(op: str) -> dict:
        out = {}
        sql = _pairs_sql(
            True,
            f"WHERE a.game_date {op} '{cut}' AND b.game_date {op} '{cut}'")
        for r in con.execute(sql):
            denom = (r["p_a"] or 0) * (r["p_b"] or 0)
            if r["pairs"] >= MIN_PAIRS and denom:
                out[(r["rel"], r["stat_a"], r["stat_b"])] = r["p_both"] / denom
        return out

    a, b = half("<"), half(">=")
    out: dict = {"cut": cut, "by_rel": {}}

    # PER RELATIONSHIP, because the pooled number is a trap: same_player pairs
    # sit near 1.5 in both halves and opponent pairs near 1.0, so the ordering
    # correlates beautifully while saying nothing about whether any individual
    # pair replicates. Pooled r was 0.873; within same_team it is 0.221.
    for rel in ("same_player", "same_team", "opponent"):
        keys = sorted(k for k in (set(a) & set(b)) if k[0] == rel)
        r = (_pearson([a[k] for k in keys], [b[k] for k in keys])
             if len(keys) >= 10 else None)
        out["by_rel"][rel] = {
            "r": r, "n": len(keys),
            "usable": bool(r is not None and r >= MIN_REPLICATION_R),
        }

    keys = sorted(set(a) & set(b))
    out["pooled_r"] = (_pearson([a[k] for k in keys], [b[k] for k in keys])
                       if len(keys) >= 10 else None)
    out["pooled_n"] = len(keys)
    out["note"] = ("pooled_r is inflated by between-relationship variance; "
                   "read by_rel")
    return out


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
            L = lift_for(rel, legs[i].get("stat"), legs[j].get("stat"))
            if abs(L - 1.0) < FLAT:
                continue
            pairs.append({"a": legs[i].get("player"), "b": legs[j].get("player"),
                          "rel": rel, "lift": round(L, 3)})
            boost *= L
    boost = min(boost, MAX_LIFT_BOOST)
    return {"independent": p, "joint": min(p * boost, 1.0),
            "boost": round(boost, 3), "pairs": pairs}


# A pairwise product overstates the true multi-way joint, and the error grows
# with entry size. 1.35 is roughly two same-team pairs' worth; beyond that the
# approximation is doing more asserting than measuring.
MAX_LIFT_BOOST = 1.35


def relationship(a: dict, b: dict) -> str:
    if a.get("player_id") and a.get("player_id") == b.get("player_id"):
        return "same_player"
    if a.get("player") and a.get("player") == b.get("player"):
        return "same_player"
    if a.get("team") and a.get("team") == b.get("team"):
        return "same_team"
    return "opponent"


def stats() -> dict:
    con = db.connect()
    rows = {r["rel"]: dict(r) for r in con.execute(
        "SELECT * FROM correlations WHERE stat_a='*' AND stat_b='*'")}
    return {"measured": len(rows),
            "lifts": {k: round(v["lift"], 4) for k, v in rows.items()
                      if v["lift"] is not None},
            "pairs": {k: v["pairs"] for k, v in rows.items()}}
