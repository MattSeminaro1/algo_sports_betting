"""How the betting behaved, as opposed to how it did.

perfstats answers "did this make money". This answers questions the same rows
can support but nobody has asked: how big the stakes were relative to what came
before them, how the account was funded, how long money sat tied up.

These are operational facts, useful for the same reason a stake-sizing rule is
useful. They are reported flatly and without advice.

THE TRAP THIS MODULE IS BUILT AROUND
------------------------------------
`transactions` and `entries` come from different scrapes and END ON DIFFERENT
DAYS. Right now transactions run two days past the last captured entry, so a
naive "what was bet in the 48h before this deposit" returns ZERO for every
recent deposit -- which reads as funding an account without betting, and is
purely an artifact of one scrape being behind the other.

So every function that relates the two is clipped to the window where BOTH
have coverage, and says how many rows it dropped and why. An analysis that
silently spans the edge of its own data will invent a behaviour change exactly
where the data stops.
"""

from __future__ import annotations

import statistics

# Imported for the side effect: `accountstore` is what registers the `entries`
# and `transactions` schemas this module reads. Depending on some other module
# having imported it first is a dependency by luck.
from shared import accountstore, db  # noqa: F401

SETTLED = ("won", "lost", "partial_win", "cashed_out")

# A deposit is related to betting that happened within this many hours before
# it. Two days rather than one: entries settle a median of ~4.5h after
# placement but a night slate lands the following morning.
CONTEXT_H = 48.0


def _marks(seq):
    return ",".join("?" * len(seq))


def coverage() -> dict:
    """Where entries and transactions BOTH have data.

    The only window in which relating the two means anything.
    """
    con = db.connect()
    e = con.execute(
        "SELECT MIN(created_ts) a, MAX(created_ts) b, COUNT(*) n "
        "FROM entries WHERE created_ts IS NOT NULL").fetchone()
    t = con.execute(
        "SELECT MIN(ts) a, MAX(ts) b, COUNT(*) n "
        "FROM transactions WHERE ts IS NOT NULL").fetchone()
    if not (e["n"] and t["n"]):
        return {"ok": False, "entries": e["n"] or 0, "transactions": t["n"] or 0,
                "why": "one side has no dated rows"}
    lo, hi = max(e["a"], t["a"]), min(e["b"], t["b"])
    return {
        # "Both sides have dated rows", which is what makes clipping possible.
        # NOT "the ranges intersect": a single entry is a degenerate interval
        # that no deposit can fall inside, and treating that as unusable turned
        # the clip off exactly when it was needed.
        "ok": True, "overlaps": hi > lo,
        "start_ts": lo, "end_ts": hi,
        "entries": e["n"], "transactions": t["n"],
        "entry_last_ts": e["b"], "txn_last_ts": t["b"],
        "lag_h": (t["b"] - e["b"]) / 3600.0,
        "why": (
            f"entries stop {(t['b'] - e['b']) / 3600.0:.0f}h before "
            f"transactions do, so anything after that point has ledger rows "
            f"and no entries to explain them. Comparisons are clipped there."
            if t["b"] > e["b"] else
            "both sources cover the same period."),
    }


def staking() -> dict:
    """Stake size against what the previous entry did.

    Rising stakes after a loss and flat ones after a win is the shape people
    mean by chasing. Falling stakes after a loss is the opposite. Either way it
    is a description of a sequence, and on a few dozen entries it is a weak
    one -- the counts are reported beside the means so that is visible.

    Confounded by bankroll, deliberately not adjusted for: a stake can fall
    after a loss because of a rule or because there was less money. This says
    which pattern occurred, not why.
    """
    rows = db.connect().execute(
        f"""SELECT amount_bet_cents bet, amount_won_cents won, created_at
            FROM entries
            WHERE result IN ({_marks(SETTLED)}) AND created_at IS NOT NULL
              AND amount_bet_cents > 0
            ORDER BY created_at, entry_id""", SETTLED).fetchall()
    after = {"win": [], "loss": []}
    prev_won = None
    for r in rows:
        if prev_won is not None:
            after["win" if prev_won else "loss"].append(r["bet"])
        prev_won = (r["won"] or 0) > (r["bet"] or 0)

    def block(v):
        if not v:
            return None
        return {"n": len(v), "mean_cents": statistics.mean(v),
                "median_cents": statistics.median(v), "max_cents": max(v)}

    w, l = block(after["win"]), block(after["loss"])
    out = {"after_win": w, "after_loss": l, "n": len(rows)}
    if w and l:
        diff = l["mean_cents"] - w["mean_cents"]
        out["diff_cents"] = diff
        out["pattern"] = (
            "stakes rise after a loss" if diff > 100 else
            "stakes fall after a loss" if diff < -100 else
            "stake is flat regardless of the previous result")
    return out


def deposit_context(hours: float = CONTEXT_H) -> dict:
    """Each deposit, with what the betting did in the window before it.

    Clipped to the overlap: a deposit later than the last captured entry has
    nothing to be explained by, and including it would show a run of deposits
    against zero betting that never happened.
    """
    cov = coverage()
    con = db.connect()
    rows, dropped = [], 0
    for d in con.execute(
            "SELECT txn_id, created_at, ts, amount_cents FROM transactions "
            "WHERE kind = 'deposit' AND ts IS NOT NULL ORDER BY ts"):
        # Drop only when the ENTIRE lookback window lies past the end of entry
        # coverage. A deposit shortly after the last captured entry still has a
        # real window behind it; one a week later has nothing but a scrape gap,
        # and would report as funding with no betting.
        if cov.get("ok") and d["ts"] - hours * 3600 > cov["entry_last_ts"]:
            dropped += 1
            continue
        p = con.execute(
            f"""SELECT COUNT(*) n,
                       COALESCE(SUM(amount_won_cents - amount_bet_cents), 0) net
                FROM entries
                WHERE result IN ({_marks(SETTLED)}) AND created_ts IS NOT NULL
                  AND created_ts BETWEEN ? AND ?""",
            (*SETTLED, d["ts"] - hours * 3600, d["ts"])).fetchone()
        rows.append({"txn_id": d["txn_id"], "created_at": d["created_at"],
                     "amount_cents": d["amount_cents"],
                     "prior_entries": p["n"], "prior_net_cents": p["net"]})

    withnet = [r for r in rows if r["prior_entries"]]
    down = [r for r in withnet if r["prior_net_cents"] < 0]
    share = (len(down) / len(withnet)) if withnet else None

    # A bare "47% of deposits followed a loss" is unreadable without knowing
    # what share of windows were losing anyway. Sampled at every entry time, a
    # losing prior window is the baseline; only the DIFFERENCE says whether
    # deposits track results at all.
    base = _losing_window_rate(hours)
    verdict = None
    if share is not None and base is not None:
        if len(withnet) < 25:
            verdict = (f"{len(withnet)} deposits with betting behind them is "
                       f"too few to separate {share:.0%} from the {base:.0%} "
                       f"of windows that were losing anyway")
        elif abs(share - base) < 0.15:
            verdict = (f"{share:.0%} against a {base:.0%} baseline -- deposits "
                       f"do not track results")
        else:
            verdict = (f"{share:.0%} against a {base:.0%} baseline -- deposits "
                       f"follow {'losses' if share > base else 'wins'}")

    return {
        "deposits": rows, "dropped_beyond_coverage": dropped,
        "window_h": hours,
        "n_with_betting": len(withnet), "n_after_a_losing_window": len(down),
        "share_after_losing": share,
        "baseline_losing_share": base,
        "verdict": verdict,
        "note": (
            f"{dropped} deposit(s) fall after the last captured entry and are "
            f"excluded -- they would otherwise show as funding with no betting, "
            f"which is a scrape gap and not a behaviour."
            if dropped else ""),
    }


def _losing_window_rate(hours: float) -> float | None:
    """What share of `hours`-windows were net-negative, sampled at every entry.

    The null for deposit_context: if deposits were placed at random moments,
    this is the rate at which they would land after a losing window anyway.
    """
    con = db.connect()
    times = [r["created_ts"] for r in con.execute(
        f"""SELECT created_ts FROM entries
            WHERE result IN ({_marks(SETTLED)}) AND created_ts IS NOT NULL
            ORDER BY created_ts""", SETTLED)]
    if not times:
        return None
    down = total = 0
    for t in times:
        r = con.execute(
            f"""SELECT COUNT(*) n,
                       COALESCE(SUM(amount_won_cents - amount_bet_cents), 0) net
                FROM entries
                WHERE result IN ({_marks(SETTLED)}) AND created_ts IS NOT NULL
                  AND created_ts BETWEEN ? AND ?""",
            (*SETTLED, t - hours * 3600, t)).fetchone()
        if r["n"]:
            total += 1
            down += r["net"] < 0
    return (down / total) if total else None


def funding() -> dict:
    """How the account was funded: size, count and cadence of deposits.

    Many small deposits and few large ones is a different operating mode from
    one float that gets drawn down, and it is the mode that decides whether any
    stake-sizing rule is even expressible -- a fractional-bankroll rule needs a
    bankroll that persists.
    """
    con = db.connect()
    r = con.execute(
        """SELECT COUNT(*) n, SUM(amount_cents) total,
                  AVG(amount_cents) avg, MIN(amount_cents) min,
                  MAX(amount_cents) max,
                  MIN(date(created_at)) first, MAX(date(created_at)) last,
                  COUNT(DISTINCT date(created_at)) days
           FROM transactions WHERE kind = 'deposit'""").fetchone()
    if not r["n"]:
        return {"n": 0}
    span = con.execute(
        "SELECT julianday(MAX(created_at)) - julianday(MIN(created_at)) d "
        "FROM transactions WHERE kind='deposit'").fetchone()["d"] or 0
    return {
        "n": r["n"], "total_cents": r["total"], "avg_cents": r["avg"],
        "min_cents": r["min"], "max_cents": r["max"],
        "first": r["first"], "last": r["last"],
        "days_with_a_deposit": r["days"],
        "span_days": round(span, 1),
        "per_week": (r["n"] / (span / 7)) if span >= 1 else None,
    }


def settle_lag() -> dict:
    """How long money sits tied up between placing and settling.

    first_settled_at, not updated_at: updated_at moves on any change, so it
    measures the last time the row was touched rather than when the bet
    resolved.
    """
    v = sorted(r["h"] for r in db.connect().execute(
        """SELECT (julianday(first_settled_at) - julianday(created_at)) * 24 h
           FROM entries
           WHERE first_settled_at IS NOT NULL AND created_at IS NOT NULL""")
        if r["h"] is not None and r["h"] >= 0)
    if not v:
        return {"n": 0}
    return {"n": len(v), "median_h": statistics.median(v),
            "min_h": v[0], "max_h": v[-1],
            "p90_h": v[min(len(v) - 1, int(0.9 * len(v)))]}


def summary() -> dict:
    return {"coverage": coverage(), "staking": staking(),
            "deposits": deposit_context(), "funding": funding(),
            "settle_lag": settle_lag()}
