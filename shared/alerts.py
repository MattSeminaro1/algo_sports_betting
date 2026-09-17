"""Event-driven alerts: rules that watch the board and say when to act.

OFF BY DEFAULT, AND DELIBERATELY HARD TO TURN ON
------------------------------------------------
Nothing here sends anything unless `alerts_enabled: true` is in
config.local.json. The default is off, evaluation is always safe to run, and
`python -m run.alerts` reports what WOULD have fired without firing it.

That is not caution for its own sake. An alert that says "place this bet" is a
recommendation with money behind it, and this project's own measurements say
every entry shape on this board currently returns -26% to -43%. A notification
that arrives at 5:40pm carries an authority the number behind it has not
earned yet.

SO A RULE MUST BACKTEST BEFORE IT MAY NOTIFY
--------------------------------------------
`backtest()` replays a rule against the graded archive: of the legs that would
have triggered it historically, how many actually hit, and how does that
compare to the 55.03% a 3-pick needs? A rule with no track record, or a losing
one, reports as NOT READY -- and `run/alerts.py --check` refuses to recommend
enabling it.

This is the piece that makes the whole archive worth having. Any system can
send a push notification; the question is whether the thing it is excited about
has ever been right.

DEDUPLICATION
-------------
A rule evaluated every few minutes would otherwise fire on the same projection
until the game starts. `alerts` records what has been delivered, keyed on
(rule, key), so each distinct opportunity notifies once.

A DRY RUN RECORDS NOTHING. If it did, every pending opportunity would be marked
seen and the first real run after enabling would be silent -- the exact moment
the feature needs to work.
"""

from __future__ import annotations

import json
import time

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts(
    rule      TEXT NOT NULL,
    key       TEXT NOT NULL,     -- the opportunity's identity, e.g. a
                                 -- projection_id: what "already told you" means
    fired_ts  REAL NOT NULL,
    payload   TEXT,
    PRIMARY KEY(rule, key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_alerts_fired ON alerts(fired_ts);
"""

db.register(_SCHEMA)

# A leg must clear this to be worth a notification. NOT the 55.03% breakeven:
# that is the point at which a 3-pick stops losing, and being woken up for a
# coin flip with no margin is worse than not being woken. The gap between the
# two is the margin for the book being slightly wrong.
DEFAULT_EDGE_PROB = 0.58

# Below this many historical legs a backtest is not evidence. Legs inside one
# game are correlated, so the games count matters more than the leg count --
# both are required.
MIN_BACKTEST_LEGS = 400
MIN_BACKTEST_GAMES = 30


def enabled() -> bool:
    """True only when config.local.json says so. Absent means off."""
    try:
        from shared.config import _load_local
        return bool(_load_local().get("alerts_enabled"))
    except Exception:  # noqa: BLE001 -- unreadable config means OFF
        return False


def _cfg(key: str, default):
    try:
        from shared.config import _load_local
        v = _load_local().get(key)
        return default if v is None else v
    except Exception:  # noqa: BLE001
        return default


# ---------- rules ----------
#
# A rule is (name, description, candidates_fn, backtest_fn). Kept as plain
# functions rather than a class hierarchy: there are two of them, and the
# indirection would cost more than it saves.

def _edge_candidates() -> list[dict]:
    """Standard-tier legs tonight that the books price above the threshold.

    Standard tier ONLY, for the reason /api/recommendations refuses everything
    else: a demon or goblin pays a multiplier that is not in the feed, so its
    EV is not computable and an alert about one would be an opinion wearing a
    number.
    """
    from batch_pickem.recommendations import _scan_recommendations

    bar = float(_cfg("alert_edge_prob", DEFAULT_EDGE_PROB))
    scan = _scan_recommendations(top=200)
    if "error" in scan:
        return []
    out = []
    for leg in scan.get("singles", []):
        if leg["prob"] < bar:
            continue
        out.append({
            "key": f"{leg['player']}|{leg['stat']}|{leg['line']}|{leg['side']}",
            "title": f"{leg['player']} {leg['side'].upper()} {leg['line']} "
                     f"{leg['stat']}",
            "detail": (f"books say {leg['prob']:.1%} "
                       f"({leg['n_books']} books), bar is {bar:.0%}"),
            "prob": leg["prob"], "league": leg["league"],
        })
    return out


def _edge_backtest() -> dict:
    """Of the legs this rule would have fired on, how many actually hit?

    Requires closing_lines joined to outcomes -- the book's PRE-GAME number
    beside the result. Anything less is not a test of the rule, it is a
    description of the board.
    """
    from batch_pickem.pushes import outcome
    from shared import linestore

    bar = float(_cfg("alert_edge_prob", DEFAULT_EDGE_PROB))
    rows = [r for r in linestore.graded_lines(line_matched_only=True)
            if (r["n_books"] or 0) >= 2
            and r["pp_tier"] == "standard"]
    fired = [r for r in rows
             if max(r["fair_prob_over"], 1 - r["fair_prob_over"]) >= bar]
    if not fired:
        return {"legs": 0, "games": 0, "pushed": 0, "hit_rate": None,
                "ready": False,
                "why": "no historical leg has ever met this rule"}

    # Graded through pushes.outcome, not `value > line`. The bare comparison is
    # corr_bets._hit, which this project already replaced everywhere else: a
    # stat landing exactly on a whole-number line is neither a win nor a loss,
    # it voids and re-prices the entry a size down. Counting it as a loss AND
    # as a trial understated the rule by more than the push rate -- on the
    # whole-number lines that are 54% of Pitcher Strikeouts, pushes.py measured
    # a 13.8% median push rate.
    #
    # The direction is conservative, so no alert was ever wrongly enabled by
    # it. But this is the function that decides whether the layer may begin
    # telling someone to place bets, and "the rule looks worse than it is" is
    # not a property to leave in the gate that grants that permission.
    hits = decided = pushed = 0
    for r in fired:
        side = "over" if r["fair_prob_over"] >= 0.5 else "under"
        res = outcome(r["value"], r["book_line"], side, r["stat_key"])
        if res == "push":
            pushed += 1
            continue
        decided += 1
        hits += 1 if res == "win" else 0
    games = len({r["game_id"] for r in fired})
    rate = (hits / decided) if decided else None
    from batch_pickem.recommendations import _leg_bar
    need = _leg_bar(3)
    # `decided`, not len(fired): a pushed leg is not evidence about the rule,
    # so it must not help clear MIN_BACKTEST_LEGS either.
    enough = decided >= MIN_BACKTEST_LEGS and games >= MIN_BACKTEST_GAMES
    beats = rate is not None and rate >= need
    return {
        "legs": decided, "games": games, "pushed": pushed, "hit_rate": rate,
        "needed": need, "beats_bar": beats,
        "ready": enough and beats,
        "why": ("ok" if enough else
                f"needs {MIN_BACKTEST_LEGS} legs across "
                f"{MIN_BACKTEST_GAMES} games; have {decided} across {games}"
                + (f" ({pushed} pushed, which is not evidence)"
                   if pushed else "")),
    }


RULES = {
    "edge_leg": {
        "description": "a standard-tier leg the books price above the alert bar",
        "candidates": _edge_candidates,
        "backtest": _edge_backtest,
    },
}


# ---------- evaluation ----------

def evaluate(rule: str | None = None) -> list[dict]:
    """Every candidate alert right now. Reads only; fires nothing."""
    out = []
    for name, spec in RULES.items():
        if rule and name != rule:
            continue
        try:
            for c in spec["candidates"]():
                out.append({"rule": name, **c})
        except Exception as e:  # noqa: BLE001 -- one broken rule must not
            out.append({"rule": name, "key": "__error__",  # hide the others
                        "title": f"rule {name} failed",
                        "detail": f"{type(e).__name__}: {e}", "error": True})
    return out


def unseen(candidates: list[dict]) -> list[dict]:
    """Candidates not already delivered."""
    if not candidates:
        return []
    con = db.connect()
    seen = {(r["rule"], r["key"]) for r in con.execute(
        "SELECT rule, key FROM alerts")}
    return [c for c in candidates if (c["rule"], c["key"]) not in seen]


def record(alerts: list[dict]) -> int:
    """Mark as delivered. Called ONLY after an actual send."""
    if not alerts:
        return 0
    now = time.time()
    con = db.connect()
    with db.write_lock:
        con.executemany(
            "INSERT OR REPLACE INTO alerts(rule, key, fired_ts, payload) "
            "VALUES(?,?,?,?)",
            [(a["rule"], a["key"], now, json.dumps(a, default=str))
             for a in alerts])
        con.commit()
    return len(alerts)


def backtest(rule: str | None = None) -> dict:
    """Per rule: would this have been worth listening to?"""
    out = {}
    for name, spec in RULES.items():
        if rule and name != rule:
            continue
        try:
            out[name] = spec["backtest"]()
        except Exception as e:  # noqa: BLE001
            out[name] = {"ready": False, "why": f"{type(e).__name__}: {e}"}
    return out


def history(limit: int = 50) -> list[dict]:
    return [dict(r) for r in db.connect().execute(
        "SELECT * FROM alerts ORDER BY fired_ts DESC LIMIT ?", (limit,))]
