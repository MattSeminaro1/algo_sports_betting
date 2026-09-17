"""What the placed entries actually did, and whether it means anything.

accountstore already owns the money truth -- deposits, withdrawals, per-entry
rows. This is the analysis on top: cumulative P&L, breakdowns, streaks, and the
question that matters more than any of them.

THE QUESTION THAT MATTERS
-------------------------
The archive says every entry shape on this board returns -26% to -43%. The
account says +35.9% ROI over 60 entries. Both can be true, because 60 parlay
entries is a tiny sample of a very high-variance process, and the whole point
of this project is not to confuse a good month with an edge.

So `bootstrap_roi()` resamples the entries with replacement and reports the
range the observed record is consistent with. If that interval spans the
model's prediction, the honest answer is "these are not distinguishable yet",
and the page says so next to the number rather than letting +36% speak alone.

That is the single most valuable thing this module does. A performance page
that shows a profit without its confidence interval is a page that will
eventually talk someone into raising their stake.

WHY BOOTSTRAP AND NOT A T-TEST
------------------------------
Parlay returns are wildly non-normal: 63% of entries return exactly zero and
the rest pay 3x to 20x. The mean of such a sample has no useful standard
error, and a t-interval on it would be arithmetic pretending to be inference.
Resampling makes no distributional assumption at all.
"""

from __future__ import annotations

import random
import statistics

from shared import db, results

# The result vocabulary, from the module that owns it. NOT from accountstore:
# importing that here opened data/board.db as a side effect of importing this
# file, which made pytest issue DDL against the live betting database during
# collection, and broke the running UI outright when its half-reloaded module
# graph had an accountstore too old to have the attribute. results.py imports
# nothing and touches nothing.
#
# SETTLED is taken from there too. Unifying VOID alone left the identical trap
# one field over -- accountstore counted `loss` and `cashout` as settled and
# this module did not, so the same two entries priced at +50% and +200% on the
# same page.
SETTLED = results.WON_OR_LOST
VOID = results.VOID

# EVERY query in this module uses these. Naming them once is the point.
#
# The first pass at this made summary() alias-aware and left the other six
# queries binding the raw tuple with `result IN (?,?,?,?)`. That was WORSE than
# before: the module had at least been uniformly alias-blind, and the fix made
# summary() disagree with by(), cumulative(), streaks() and _settled_rows() --
# all of which land in one /performance payload. verdict() was the worst of
# them, resampling _settled_rows() while taking `observed` from summary(), so
# the p-value was computed against a different population than the statistic.
#
# A test asserts no raw `result IN` / `result =` comparison survives here, so
# the seventh query cannot reintroduce it.
_SETTLED_SQL = results.sql_in("result", SETTLED)
_SETTLED_ARGS = list(results.spellings(SETTLED))
_VOID_SQL = results.sql_in("result", VOID)
_VOID_ARGS = list(results.spellings(VOID))
_WON_SQL = results.sql_in("result", ("won",))
_WON_ARGS = list(results.spellings(("won",)))
_LOST_SQL = results.sql_in("result", ("lost",))
_LOST_ARGS = list(results.spellings(("lost",)))
_PENDING_SQL = results.sql_in("result", ("pending",))
_PENDING_ARGS = list(results.spellings(("pending",)))

# TWO DEFINITIONS OF A WIN, AND THIS MODULE USED TO HOLD BOTH SILENTLY.
#
# summary()['won'] and by()['won'] count only a clean `won`. streaks() counts
# partial_win and cashed_out as wins too. Both render on /performance, and on
# the live book that is a 38.2% headline win rate beside a streak calculation
# treating 23 of 55 as wins -- with nothing on the page saying they are
# answering different questions.
#
# Neither is wrong. A partial win DID return money; it also did not hit. So
# both are reported, labelled, and the page shows them side by side rather
# than picking one on the reader's behalf.
ANY_WIN = ("won", "partial_win", "cashed_out")
_ANY_WIN_SQL = results.sql_in("result", ANY_WIN)
_ANY_WIN_ARGS = list(results.spellings(ANY_WIN))


def summary() -> dict:
    """Staked, returned, net and ROI over settled entries."""
    con = db.connect()
    r = con.execute(
        f"""SELECT COUNT(*)                           AS n,
                   SUM(COALESCE(amount_bet_cents, 0)) AS staked,
                   SUM(COALESCE(amount_won_cents, 0)) AS returned,
                   SUM({_WON_SQL})                    AS won,
                   SUM({_ANY_WIN_SQL})                AS won_any,
                   SUM({_LOST_SQL})                   AS lost
            FROM entries WHERE {_SETTLED_SQL}""",
        _WON_ARGS + _ANY_WIN_ARGS + _LOST_ARGS + _SETTLED_ARGS).fetchone()
    staked = r["staked"] or 0
    returned = r["returned"] or 0
    voided = con.execute(
        f"SELECT COUNT(*) n, SUM(COALESCE(amount_bet_cents, 0)) c FROM entries "
        f"WHERE {_VOID_SQL}", _VOID_ARGS).fetchone()
    pending = con.execute(
        f"SELECT COUNT(*) n, SUM(COALESCE(amount_bet_cents, 0)) c FROM entries "
        f"WHERE {_PENDING_SQL}", _PENDING_ARGS).fetchone()
    return {
        "settled": r["n"] or 0,
        "won": r["won"] or 0,
        "lost": r["lost"] or 0,
        "win_rate": (r["won"] / r["n"]) if r["n"] else None,
        # The other definition, reported beside the first rather than instead
        # of it. streaks() has always used this one.
        "won_any": r["won_any"] or 0,
        "win_rate_any": (r["won_any"] / r["n"]) if r["n"] else None,
        "staked_cents": staked,
        "returned_cents": returned,
        "net_cents": returned - staked,
        "roi": ((returned - staked) / staked) if staked else None,
        "voided": voided["n"] or 0,
        "voided_cents": voided["c"] or 0,
        "pending": pending["n"] or 0,
        "pending_cents": pending["c"] or 0,
    }


def _settled_rows() -> list[tuple[int, int]]:
    return [(r[0] or 0, r[1] or 0) for r in db.connect().execute(
        f"SELECT amount_bet_cents, amount_won_cents FROM entries "
        f"WHERE {_SETTLED_SQL}", _SETTLED_ARGS)]


def bootstrap_roi(trials: int = 5000, seed: int = 7) -> dict:
    """The range of ROIs this record is consistent with.

    Resamples entries with replacement `trials` times. The width of the result
    is the finding: on a few dozen parlays it is enormous, and a headline
    return sitting inside a band that also contains the model's prediction is
    not evidence of an edge.

    Seeded, so the same data always produces the same interval -- a confidence
    band that shifts on every page load invites re-rolling until it says
    something nice.
    """
    rows = _settled_rows()
    n = len(rows)
    if n < 10:
        return {"n": n, "why": f"needs 10+ settled entries; have {n}"}
    rng = random.Random(seed)
    rois = []
    for _ in range(trials):
        staked = returned = 0
        for _ in range(n):
            b, w = rows[rng.randrange(n)]
            staked += b
            returned += w
        if staked:
            rois.append((returned - staked) / staked)
    rois.sort()
    def q(p):
        return rois[min(len(rois) - 1, int(p * len(rois)))]
    observed = summary()["roi"]
    return {
        "n": n, "trials": trials, "observed": observed,
        "p05": q(0.05), "p50": q(0.50), "p95": q(0.95),
        "sd": statistics.pstdev(rois) if len(rois) > 1 else None,
        "p_negative": sum(1 for r in rois if r < 0) / len(rois),
    }


# EV of a RANDOM standard entry on this board, measured by run.measure. It is
# the baseline for "did picking legs beat not picking them" -- NOT a prediction
# of what any particular entry is worth.
RANDOM_ENTRY_EV = -0.26


def verdict(model_ev: float = RANDOM_ENTRY_EV) -> dict:
    """Is the record distinguishable from betting this board at random?

    WHAT THE BASELINE IS, AND IS NOT
    `model_ev` is the EV of a RANDOM standard entry, measured across 31,521
    graded legs. Selected entries are supposed to beat it -- that is the entire
    purpose of the recommendation engine -- so clearing this bar is evidence
    that selection is doing something, not evidence of a profitable system.

    It is also the wrong baseline in one direction worth naming: these entries
    include goblin legs, which hit at 66% and pay less, so their mix is not the
    standard-tier mix the -26% was computed on.

    Two tests, because they answer different questions:

      bootstrap   what range is the observed record consistent with? Wide on
                  46 parlays -- that width IS the finding.
      null test   if the board really paid model_ev, how often would a record
                  this good happen anyway? A p-value, and the sharper question.

    Both are reported. Neither is called proof.
    """
    b = bootstrap_roi()
    if "p05" not in b:
        return {**b, "verdict": "insufficient"}
    nt = null_test(model_ev=model_ev)
    p = nt.get("p_value")
    covers = b["p05"] <= model_ev <= b["p95"]

    if p is None:
        label = "not distinguishable" if covers else "unclear"
    elif p >= 0.10:
        label = "not distinguishable from luck"
    elif p >= 0.01:
        label = "suggestive, far from established"
    else:
        label = "unlikely to be luck alone"

    return {
        **b, "model_ev": model_ev, "covers_model": covers,
        "p_value": p, "null_p50": nt.get("null_p50"),
        "implied_win_rate": nt.get("implied_win_rate"),
        "verdict": label,
        "width": b["p95"] - b["p05"],
        "why": (
            f"{b['n']} settled entries. A 90% bootstrap interval runs "
            f"{b['p05']:+.0%} to {b['p95']:+.0%} -- "
            f"{(b['p95'] - b['p05']) * 100:.0f} points wide, which is what a "
            f"few dozen parlays buys you. Against a random entry on this board "
            f"({model_ev:+.0%}), a run this good happens "
            + (f"{p:.1%} of the time by luck alone." if p is not None
               else "at an unknown rate.")),
        "caveat": (
            "This compares to a RANDOM entry, and these were selected -- "
            "beating it is the system working, not a proven edge. The sample "
            "is also mixed-tier, while the baseline is standard-only."),
    }


def null_test(model_ev: float = -0.26, trials: int = 20000,
              seed: int = 7) -> dict:
    """If the board really pays `model_ev`, how often would this record happen?

    Sharper than the bootstrap, which only asks "what range is the observed
    data consistent with". This asks the question that actually matters: given
    the payout each entry was offered, and assuming the board is exactly as bad
    as the archive says, what fraction of 46-entry runs finish at least this
    far up?

    Each entry keeps its real stake and its real multiplier
    (amount_to_win / amount_bet), and the win probability is set so its EV is
    exactly `model_ev`:  p = (1 + model_ev) / multiplier.

    A p-value of 0.15 means one run in seven does this well by luck alone --
    on 46 parlays that is not an edge, it is a Tuesday.
    """
    rows = [(r[0] or 0, (r[1] or 0) / (r[0] or 1))
            for r in db.connect().execute(
                f"""SELECT amount_bet_cents, amount_to_win_cents FROM entries
                    WHERE {_SETTLED_SQL} AND amount_bet_cents > 0
                      AND amount_to_win_cents > 0""", _SETTLED_ARGS)]
    if len(rows) < 10:
        return {"n": len(rows),
                "why": f"needs 10+ entries with a recorded payout; "
                       f"have {len(rows)}"}
    observed = summary()["roi"]
    if observed is None:
        return {"n": len(rows), "why": "no settled stake"}

    rng = random.Random(seed)
    atleast = 0
    sims = []
    for _ in range(trials):
        staked = returned = 0.0
        for stake, mult in rows:
            p = (1.0 + model_ev) / mult if mult > 0 else 0.0
            staked += stake
            if rng.random() < p:
                returned += stake * mult
        roi = (returned - staked) / staked if staked else 0.0
        sims.append(roi)
        if roi >= observed:
            atleast += 1
    sims.sort()
    return {
        "n": len(rows), "trials": trials, "model_ev": model_ev,
        "observed": observed,
        "p_value": atleast / trials,
        "null_p50": sims[len(sims) // 2],
        "null_p95": sims[int(0.95 * len(sims))],
        "implied_win_rate": sum((1.0 + model_ev) / m for _s, m in rows) / len(rows),
    }


def reconcile() -> dict:
    """Do the entries account for the money the ledger moved?

    They do not, and the gap is worth showing rather than smoothing. The
    transaction ledger is the bank record; `entries` is whatever a scrape
    happened to capture, and entries mined out of the ledger carry a stake but
    not always the matching return. A performance page built only on `entries`
    silently under-reports.
    """
    con = db.connect()
    txn = {r["kind"]: (r["c"] or 0) for r in con.execute(
        "SELECT kind, SUM(amount_cents) c FROM transactions GROUP BY kind")}
    e = con.execute(
        "SELECT SUM(amount_bet_cents) s, SUM(amount_won_cents) w "
        "FROM entries").fetchone()
    t_staked, t_returned = txn.get("stake", 0), txn.get("return", 0)
    e_staked, e_returned = e["s"] or 0, e["w"] or 0
    return {
        "txn_staked_cents": t_staked, "entry_staked_cents": e_staked,
        "txn_returned_cents": t_returned, "entry_returned_cents": e_returned,
        "staked_gap_cents": t_staked - e_staked,
        "returned_gap_cents": t_returned - e_returned,
        "entry_coverage": (e_returned / t_returned) if t_returned else None,
        "txn_net_cents": t_returned - t_staked,
        "entry_net_cents": e_returned - e_staked,
        "note": ("The ledger is the bank record and is the one to believe. "
                 "Entries cover only what a scrape captured, so a shortfall "
                 "here is missing rows, not lost money."),
    }


def cumulative() -> list[dict]:
    """Running net position by day, for a chart.

    Ordered by entry date, not settlement, because that is when the decision
    was made -- a chart ordered by payout date makes a losing streak look like
    a flat line followed by a cliff.
    """
    rows = db.connect().execute(
        f"""SELECT date(created_at) AS d,
                   SUM(COALESCE(amount_won_cents, 0)
                       - COALESCE(amount_bet_cents, 0)) AS net,
                   SUM(COALESCE(amount_bet_cents, 0))   AS staked,
                   COUNT(*)                             AS n
            FROM entries WHERE {_SETTLED_SQL} AND created_at IS NOT NULL
            GROUP BY d ORDER BY d""", _SETTLED_ARGS).fetchall()
    out, run, run_staked = [], 0, 0
    for r in rows:
        run += r["net"] or 0
        run_staked += r["staked"] or 0
        out.append({"date": r["d"], "entries": r["n"],
                    "net_cents": r["net"] or 0, "cum_cents": run,
                    "cum_roi": (run / run_staked) if run_staked else None})
    return out


def norm_sport(label) -> str:
    """`MIXED: WNBA,MLB` and `MIXED: MLB,WNBA` are one bucket, not two.

    The account stores the sport of a cross-sport entry as a joined list in
    whichever order the legs came back, which is arbitrary. Left alone it
    halves the sample of every mixed shape and reports two ROIs that differ
    only by sampling noise -- the same unordered-pair bug the correlation
    table had, in a different table.
    """
    if not label:
        return "unknown"
    s = str(label)
    if not s.upper().startswith("MIXED"):
        return s
    head, _, rest = s.partition(":")
    parts = sorted({p.strip() for p in rest.split(",") if p.strip()})
    return f"{head.strip()}: {','.join(parts)}" if parts else s


def by(dimension: str) -> list[dict]:
    """Record split by entry size, sport or game mode.

    Small buckets are kept and labelled rather than hidden: "5-pick, 1 entry,
    -100%" is honest and a page that silently drops it implies the split was
    exhaustive.
    """
    col = {"size": "parlay_count", "sport": "sport",
           "mode": "game_mode"}.get(dimension)
    if not col:
        return []
    rows = [dict(r) for r in db.connect().execute(
        f"""SELECT {col} AS bucket, COUNT(*) n,
                   SUM({_WON_SQL})                    AS won,
                   SUM(COALESCE(amount_bet_cents, 0)) AS staked,
                   SUM(COALESCE(amount_won_cents, 0)) AS returned,
                   ROUND(1.0 * SUM(COALESCE(amount_won_cents, 0)
                                   - COALESCE(amount_bet_cents, 0))
                         / NULLIF(SUM(COALESCE(amount_bet_cents, 0)), 0), 4) AS roi
            FROM entries WHERE {_SETTLED_SQL}
            GROUP BY bucket ORDER BY n DESC""",
        _WON_ARGS + _SETTLED_ARGS)]
    if dimension != "sport":
        return rows

    merged: dict[str, dict] = {}
    for r in rows:
        key = norm_sport(r["bucket"])
        m = merged.setdefault(key, {"bucket": key, "n": 0, "won": 0,
                                    "staked": 0, "returned": 0})
        for f in ("n", "won", "staked", "returned"):
            m[f] += r[f] or 0
    for m in merged.values():
        m["roi"] = (round((m["returned"] - m["staked"]) / m["staked"], 4)
                    if m["staked"] else None)
    return sorted(merged.values(), key=lambda m: -m["n"])


MIN_BUCKET = 10


def by_hour(trials: int = 5000, seed: int = 7) -> dict:
    """ROI by hour of day, and whether the best hour means anything.

    The motivating observation: 29 of 68 entries were placed at 17:00 local,
    which is when the unattended 5PM CT scan runs, and those returned +136.6%
    on $320 while every other hour combined returned -5.6% on $430.

    That is the most exciting-looking number this module has ever produced,
    and it is reported WITH the test that tries to kill it, because it has
    two problems a bare split would hide:

      * 23 settled entries in the winning bucket. High-variance parlay
        returns, tiny sample.
      * the bucket was CHOSEN AFTER LOOKING. Eight hours were compared and
        the best one reported, so the relevant question is not "could 17:00
        do this by luck" but "could the BEST OF EIGHT do this by luck", which
        is a much easier bar for chance to clear.

    So the permutation test shuffles the hour labels across entries, keeping
    every bucket's size, and records the largest gap ANY bucket shows against
    the rest. p is the share of shuffles whose best bucket beat the real
    one -- which prices the second problem instead of ignoring it.

    Refuses rather than guesses: a bucket under MIN_BUCKET settled entries is
    reported with its numbers and excluded from the test.
    """
    con = db.connect()
    rows = [(r[0], r[1] or 0, r[2] or 0) for r in con.execute(
        f"""SELECT created_ts, COALESCE(amount_bet_cents, 0),
                   COALESCE(amount_won_cents, 0)
            FROM entries
            WHERE {_SETTLED_SQL} AND created_ts IS NOT NULL""",
        _SETTLED_ARGS)]
    if not rows:
        return {"hours": [], "n": 0, "why": "no settled entries with a time"}

    import datetime

    hours = [datetime.datetime.fromtimestamp(ts).hour for ts, _b, _w in rows]
    stakes = [b for _t, b, _w in rows]
    returns = [w for _t, _b, w in rows]

    def roi(idx) -> float | None:
        s = sum(stakes[i] for i in idx)
        return (sum(returns[i] for i in idx) - s) / s if s else None

    buckets: dict[int, list[int]] = {}
    for i, h in enumerate(hours):
        buckets.setdefault(h, []).append(i)

    out = []
    for h in sorted(buckets):
        idx = buckets[h]
        out.append({"hour": h, "n": len(idx),
                    "staked_cents": sum(stakes[i] for i in idx),
                    "returned_cents": sum(returns[i] for i in idx),
                    "roi": roi(idx),
                    "trusted": len(idx) >= MIN_BUCKET})

    all_idx = set(range(len(rows)))

    def gap(idx) -> float:
        """This bucket's ROI minus the rest's. None-safe."""
        a, b = roi(idx), roi(all_idx - set(idx))
        return -1e9 if a is None or b is None else a - b

    testable = [h for h in buckets if len(buckets[h]) >= MIN_BUCKET]
    if not testable:
        return {"hours": out, "n": len(rows), "p_value": None,
                "why": f"no hour has {MIN_BUCKET}+ settled entries; "
                       f"the split is descriptive only"}

    best_h = max(testable, key=lambda h: gap(buckets[h]))
    observed = gap(buckets[best_h])

    rnd = random.Random(seed)
    sizes = {h: len(buckets[h]) for h in buckets}
    beat = 0
    for _ in range(trials):
        order = list(range(len(rows)))
        rnd.shuffle(order)
        cut, shuffled = 0, {}
        for h, size in sizes.items():
            shuffled[h] = order[cut:cut + size]
            cut += size
        # The BEST bucket in this shuffle, not the same hour -- that is what
        # makes this a test of "best of eight" rather than of 17:00.
        if max(gap(shuffled[h]) for h in testable) >= observed:
            beat += 1
    p = beat / trials

    # HOW MANY BUCKETS WERE ELIGIBLE CHANGES WHAT p MEANS, so it is reported.
    #
    # With several, this is a best-of-N test and the null's max over buckets
    # is doing real work. With exactly one, no selection happened at all --
    # the bucket was picked by SAMPLE SIZE, a rule fixed before any result was
    # seen, so it is an ordinary single comparison. Saying "best of 1" would
    # imply a correction that is not there.
    single = len(testable) == 1
    how = ("Only one hour has enough settled entries, so this is a single "
           f"comparison chosen by sample size, not the best of {len(buckets)}."
           if single else
           f"Against shuffled hour labels, the best of {len(testable)} "
           f"eligible buckets does that well {p * 100:.1f}% of the time.")
    return {
        "hours": out, "n": len(rows), "best_hour": best_h,
        "gap": observed, "p_value": p, "trials": trials,
        "n_testable": len(testable), "n_buckets": len(buckets),
        "selection_corrected": not single,
        "significant": p < 0.05,
        "why": (f"{sizes[best_h]} settled entries at {best_h:02d}:00 returned "
                f"{observed * 100:+.0f} points more than the rest. {how} "
                f"p={p:.3f}."),
        "caveat": ("An hour is not a strategy. Entries at one hour are also "
                   "clustered in TIME, so a single hot slate lands entirely "
                   "inside one bucket and this test cannot tell that from a "
                   "good hour. It also assumes the hour is what differs; "
                   "17:00 is when the unattended scan runs, but nothing here "
                   "verifies those entries came from it."),
    }


def streaks() -> dict:
    """Longest runs, which is what a losing patch feels like from inside."""
    seq = [r[0] for r in db.connect().execute(
        f"SELECT result FROM entries WHERE {_SETTLED_SQL} "
        f"AND created_at IS NOT NULL ORDER BY created_at", _SETTLED_ARGS)]
    best = {"won": 0, "lost": 0}
    cur_kind, cur = None, 0
    for s in seq:
        # ANY_WIN, the same tuple summary() reports as won_any -- so the two
        # halves of the page cannot drift apart again without the constant
        # moving. canonical() because `Won` and `cashout` are the same
        # outcomes as `won` and `cashed_out`, and a raw membership test calls
        # both of them losses.
        kind = "won" if results.canonical(s) in ANY_WIN else "lost"
        cur = cur + 1 if kind == cur_kind else 1
        cur_kind = kind
        best[kind] = max(best[kind], cur)
    return {"longest_win": best["won"], "longest_loss": best["lost"],
            "current": {"kind": cur_kind, "length": cur} if seq else None,
            "n": len(seq)}


def bankroll() -> dict:
    """Money in versus money out -- the only number that is not an estimate.

    Deposits and withdrawals are bank facts. Entry P&L is derived from rows
    that a failed scrape can leave stale, so when the two disagree, the
    transaction ledger is the one to believe.
    """
    con = db.connect()
    rows = {r["kind"]: r["c"] for r in con.execute(
        "SELECT kind, SUM(amount_cents) c FROM transactions GROUP BY kind")}
    dep = rows.get("deposit", 0) or 0
    wd = rows.get("withdrawal", 0) or 0
    return {"deposited_cents": dep, "withdrawn_cents": wd,
            "net_cents": wd - dep,
            "staked_cents": rows.get("stake", 0) or 0,
            "returned_cents": rows.get("return", 0) or 0}
