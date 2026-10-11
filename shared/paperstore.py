"""Entries the recommender WOULD have placed, and what they would have paid.

WHY THIS AND NOT run/shadow.py, which already grades what was recommended: that
module scores LEGS, and says so in its own docstring. An entry is all-must-hit,
so a leg rate does not convert to money by any route a human can do in their
head. The goblin tier settled that argument on 2026-09-29: 67.5% of legs land,
the rate replicates across halves, and a real 3-pick containing one pays 3.5x
for a -41% expected return. A leg scoreboard reading "67%" beside that is not
wrong, it is unrelated to the question.

So this records the ENTRY -- its legs, its size, the multiplier it needed and the
one it would have been paid -- and settles it against `graded_legs` afterwards.

NOTHING IS TUNED ON THIS, WHICH IS THE POINT. Every row is written before the
games are played, from a report that was already generated for a human. That
makes it a forward record rather than a backtest, and the difference is the
whole value: this archive has produced a pair-correlation lift that backtested
beautifully and replicated at r = 0.027, and a ranking rule that maximised
reported edge by selecting the worst-quality book. A forward record is immune to
both, because the prediction was fixed before the outcome existed.

A PUSH IS NOT A LOSS and the arithmetic has to know it. A whole-number line that
lands exactly voids the leg and re-prices the entry at the rung for its
surviving size -- a 3-pick with one push pays the 2-pick multiplier. Counting it
as a loss is how reported ROI once read -16.6% when the ledger said -7.1%:
thirty-seven refunds treated as total losses. `batch_pickem.pushes` already
holds that table; this defers to it rather than restating it.

STAKE IS FLAT AND FICTIONAL. One unit per entry, so the P&L is a return per
entry and not a bankroll simulation. Kelly sizing on an edge this archive has
not established would be a second unmeasured decision stacked on the first.
"""

from __future__ import annotations

import datetime
import json
import time

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_entries(
    entry_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    placed_ts   REAL NOT NULL,
    slate_date  TEXT NOT NULL,
    source      TEXT NOT NULL,      -- batch | elixir
    section     TEXT,               -- edge | promo | corr-<league>
    confidence  TEXT,               -- HIGH | MED | LOW
    n_legs      INTEGER NOT NULL,
    breakeven   REAL,               -- multiplier the app had to show to be +EV
    ev_claimed  REAL,               -- what the recommender said the EV was
    stake       REAL NOT NULL DEFAULT 1.0,
    legs_json   TEXT NOT NULL,      -- [{player,key,side,line,stat}, ...]
    -- push | auto. See the ensure_column call below for what the distinction
    -- means and why the two are never summed. It is declared HERE as well so a
    -- fresh database has it: the schema describes a new install and
    -- ensure_column migrates a live one, and a column that exists in only one of
    -- those places works in production and fails in every test.
    trigger     TEXT DEFAULT 'push',
    -- filled by settlement, NULL until then
    status      TEXT,               -- won | lost | void | ungradeable
                                    --   | unresolvable  (see retire_unresolvable)
    graded_legs INTEGER,            -- how many of n_legs could be graded
    pushed      INTEGER,            -- legs that landed exactly on the line
    payout      REAL,               -- multiple returned, 0.0 for a loss
    settled_ts  REAL
);
-- ONE ENTRY PER (slate, source, section, legs). A report re-read at 17:20 and
-- again at 17:40 is the same recommendation, not two, and counting it twice
-- would inflate every rate by however often the job happened to run.
CREATE UNIQUE INDEX IF NOT EXISTS ux_paper_entry
    ON paper_entries(slate_date, source, section, legs_json);
CREATE INDEX IF NOT EXISTS ix_paper_status ON paper_entries(status, slate_date);
"""

db.register(_SCHEMA)

# WHAT PROMPTED THE ENTRY, added 2026-09-30 and kept separate from `source` on
# purpose. `source` is WHICH RECOMMENDER said it; this is WHY it was recorded:
#
#   push   it was in the report or shortlist a human was actually sent. This is
#          the question "would following the daily push have made money".
#   auto   a simulated bettor watching the board through the day placed it
#          because the recommender called it +EV. A different question: "would a
#          bot acting on every +EV call have made money".
#
# THEY MUST NOT BE MERGED INTO ONE ROI WITHOUT SAYING SO, and the reason is this
# repo's oldest lesson. `max_by(line_edge)` maximised reported edge by selecting
# the worst-quality book; sampling the same board twelve times a day and keeping
# what looks best is the same operation wearing a different hat. Mixing the two
# would report the maximum of many draws as though it were one recommendation.
#
# What makes `auto` legitimate rather than that failure: PrizePicks entries lock
# at game time, so an entry the board offered at 10am for a 7pm game is a real
# placeable bet and not a retrospective pick. And the unique index dedupes on the
# LEG SET, so re-sampling the same recommendation hourly records it once -- the
# count grows only when the recommendation itself changes.
db.ensure_column("paper_entries", "trigger", "TEXT DEFAULT 'push'")


# How far past the slate a leg's game may legitimately fall.
#
# A board posted on day D carries the next few days as well, which is the whole
# reason the slate date is not the game date. The batch itself drops "legs whose
# games fall outside the current slate", so a recommendation reaches at most a
# day or two ahead -- an NFL Sunday leg off a Friday board being the long case.
#
# TUNED ON THE 139 UNRESOLVED ENTRIES, which is the honest way to pick it:
#
#     window   uniquely resolved   ambiguous   not found
#     +0d                   102           0         307
#     +1d                   289          20         100
#     +2d                   311          56          42
#     +3d                   270         103          36
#     +7d                   189         191          29
#
# +2 is the peak. Past it the same player turns up on several dates inside the
# window and the leg stops being resolvable at all, which is why a wider net
# catches LESS: ambiguity is refused, not guessed.
PAPER_DATE_WINDOW_D = 2


def board_game_date(player: str, stat: str, slate_date: str) -> str | None:
    """The date this player plays this stat, or None if it is not a single day.

    REFUSE-ON-AMBIGUITY, and the first version of this did not. It took
    `ORDER BY start_time LIMIT 1` -- the earliest board row -- which guesses: an
    MLB regular is on the board for several days at once, so the soonest game is
    not necessarily this leg's. Stamping it would grade the entry against the
    wrong box score, and a wrong number is worse here than a missing one. The
    whole worth of this archive is that each prediction was fixed before its
    outcome existed.

    The leg's `line` is deliberately NOT used to narrow this, though it is
    tempting and it is right there. Lines MOVE between snapshots, so matching it
    exactly finds fewer games rather than more: measured over the same 139
    entries, adding it took unique resolutions from 105 down to 84 and pushed 45
    legs into "not on the board".
    """
    dates = board_date_candidates(player, stat, slate_date)
    return dates[0] if len(dates) == 1 else None


def board_date_candidates(player: str, stat: str, slate_date: str) -> list[str]:
    """Every date the board shows this player and stat in the window, sorted.

    SPLIT OUT OF board_game_date 2026-10-07 because "the board has no row for
    this leg" and "the board has three and cannot choose" both arrive there as
    None, and retire_unresolvable() must act on the first and never the second.
    An absent leg can never be dated; an ambiguous one already HAS its dates and
    is one discriminator away from being gradeable, so retiring it would throw
    away a recoverable entry.

    One definition, three callers: board_game_date above, the retirement
    criterion, and run/paper_stamp_dates.board_dates, which reports the full
    list so it can say WHY a leg was left alone.
    """
    try:
        rows = db.connect().execute(
            "SELECT DISTINCT date(start_time) d FROM board "
            "WHERE lower(player) = lower(?) AND lower(stat) = lower(?) "
            "AND start_time IS NOT NULL "
            "AND date(start_time) BETWEEN ? AND date(?, ?)",
            (player, stat, slate_date, slate_date,
             f"+{PAPER_DATE_WINDOW_D} day")).fetchall()
    except Exception:                               # noqa: BLE001
        return []

    return sorted({r["d"] for r in rows if r["d"]})


def _with_game_date(leg: dict, slate_date: str) -> dict:
    """Stamp the leg with the DATE ITS GAME IS PLAYED, resolved from the board.

    THE BUG THIS CLOSES, and it is the single largest reason the paper archive
    is unreadable. Settlement looked outcomes up by the SLATE date -- the day
    the entry was recorded -- but the board carries future-week postings, so a
    Saturday entry routinely contains a Sunday NFL leg. Measured 2026-10-06:
    Sam LaPorta's 8 receptions sat in `graded_legs` dated 2026-10-05 against an
    entry recorded on the 3rd, and the lookup only ever asked about the 3rd. The
    outcome was there the whole time. 105 legs across 132 ungradeable entries
    are in that state.

    It cannot be fixed from the stored leg, because `parse_legs` reads the PUSH
    TEXT and the push carries no per-leg date -- only "locks in 94m" per entry.
    So it is resolved HERE, at record time, while `board` still holds the row:
    the batch prunes the board every run, which is also why the legs already
    recorded can never be repaired exactly.

    Falls back to the slate date, which is what every pre-2026-10-06 row
    effectively has and what a leg off a board row we cannot find still gets.
    Correct for same-day slates, which is most of MLB and all of WNBA.
    """
    # A CALLER THAT ALREADY KNOWS WINS. The Elixir recommender carries
    # start_time on every leg and has no need of this lookup, and a re-record of
    # an entry whose board rows are long pruned must not have its date rewritten
    # to the slate's. Only legs that arrive without one are resolved here.
    if leg.get("game_date"):
        return dict(leg)

    player = leg.get("player")
    stat = (leg.get("stat") or "").strip()
    if not player or not stat:
        return dict(leg, game_date=slate_date)

    found = board_game_date(player, stat, slate_date)
    # Ambiguous, or not on the board at all. Fall back to the slate, which is
    # what every row written before this carried and is correct for a same-day
    # slate -- and leaves run/paper_stamp_dates.py able to tell the difference.
    return dict(leg, game_date=found or slate_date)


def record(slate_date: str, source: str, plays: list[dict],
           stake: float = 1.0, trigger: str = "push") -> int:
    """Write what would have been placed. Returns rows actually inserted.

    `INSERT OR IGNORE` against the unique index, so re-recording the same
    report is free and idempotent -- the 17:20 job and a hand re-run on the same
    slate must not produce two entries for one recommendation.
    """
    if not plays:
        return 0
    con = db.connect()
    rows = []
    for p in plays:
        legs = p.get("legs") or []
        if not legs:
            continue
        legs = [_with_game_date(leg, slate_date) for leg in legs]
        rows.append((
            time.time(), slate_date, source, p.get("section"),
            p.get("confidence"), len(legs), p.get("breakeven"),
            p.get("ev"), stake,
            # sort_keys so the same entry serialises identically every time;
            # without it the unique index would not deduplicate.
            json.dumps(legs, sort_keys=True),
            trigger,
        ))
    if not rows:
        return 0
    with db.write_lock:
        cur = con.executemany(
            "INSERT OR IGNORE INTO paper_entries("
            "placed_ts, slate_date, source, section, confidence, n_legs, "
            "breakeven, ev_claimed, stake, legs_json, trigger) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
        con.commit()
    return cur.rowcount or 0


def pending(slate_date: str | None = None,
            retry_ungradeable: bool = True) -> list[dict]:
    """Entries still waiting for a verdict.

    `ungradeable` COUNTS AS WAITING, and that is a fix rather than a nicety.
    It used to mean `status IS NULL` only, so an entry graded once and found
    ungradeable was never looked at again -- and the settle job runs at 11:05
    while the simulated bettor places from 09:00, so every auto entry on TODAY's
    slate was settled before its games were played and buried permanently.
    Measured 2026-09-30: nine entries placed between 00:00 and 04:00 were marked
    ungradeable at 11:05 the same morning and would never have been retried.

    `ungradeable` is "the archive holds no outcome for at least one leg YET".
    settle_espn and backfill widen that coverage every day, so it is a state to
    revisit, not a verdict. won/lost/void ARE verdicts and are never revisited.

    The Elixir panel's comment claimed an ungradeable entry "is re-examined when
    re-settled by hand". It was not -- `settle_slate` calls this function, so by
    hand or on a schedule it was equally skipped.
    """
    # `unresolvable` is EXCLUDED HERE BY BEING ABSENT, which is the whole
    # mechanism -- see retire_unresolvable(). It is deliberately not a verdict
    # and deliberately not retried: an entry whose leg can never be dated has
    # nothing left to wait for, and retrying it every pass is the only cost of
    # keeping it. Reopened by reopen_unresolvable() if that ever stops holding.
    statuses = ("status IS NULL" if not retry_ungradeable
                else "(status IS NULL OR status = 'ungradeable')")
    sql = (f"SELECT * FROM paper_entries WHERE {statuses}"
           + (" AND slate_date = ?" if slate_date else "")
           + " ORDER BY entry_id")
    args = (slate_date,) if slate_date else ()
    return [dict(r) for r in db.connect().execute(sql, args)]


def outcome_candidates(entries: list[dict], slate_date: str) -> dict:
    """(key, stat) -> every actual value across the dates the leg COULD be on.

    For legs whose date stayed ambiguous: the board shows the player on two or
    three dates inside the window and nothing in the stored leg chooses between
    them. Collecting all the values lets _leg_value ask the one question that
    can be answered safely -- whether the verdict is the SAME whichever game it
    was. Measured over the 38 still-ambiguous legs on 2026-10-06: 15 agree, 6
    genuinely differ, and 17 have a candidate date with no outcome at all.
    """
    from shared.names import name_key

    want = set()
    for e in entries:
        try:
            legs = json.loads(e["legs_json"])
        except Exception:                           # noqa: BLE001
            continue
        for leg in legs:
            player, stat = leg.get("player"), leg.get("stat")
            if player and stat:
                want.add((player, stat))
    if not want:
        return {}

    out: dict = {}
    con = db.connect()
    for player, stat in want:
        rows = con.execute(
            "SELECT DISTINCT g.game_date, MAX(g.value) v FROM graded_legs g "
            "WHERE lower(g.player) = lower(?) AND lower(g.stat) = lower(?) "
            "AND g.game_date BETWEEN ? AND date(?, ?) "
            "AND g.value IS NOT NULL GROUP BY g.game_date",
            (player, stat, slate_date, slate_date,
             f"+{PAPER_DATE_WINDOW_D} day")).fetchall()
        vals = [float(r["v"]) for r in rows if r["v"] is not None]
        if len(vals) > 1:
            out[(name_key(player), (stat or "").lower())] = vals
    return out


def _agreed_value(leg: dict, candidates: dict | None) -> float | None:
    """A value for an ambiguous leg, but ONLY when the verdict cannot differ.

    If the player's stat came out 2 on Saturday and 3 on Sunday and the leg is
    Over 0.5, it hit either way -- the ambiguity is real and irrelevant, and
    refusing to grade it throws away a settled result for no gain. If the leg is
    Over 2.5, the two days disagree and it must stay ungradeable: guessing there
    would write a wrong verdict into the one record whose whole worth is that
    the prediction was fixed before the outcome.

    Returns any one of the agreeing values. settle() uses it for nothing but
    grade_leg, so a representative is as good as the right one BY CONSTRUCTION
    -- they all produce the same answer, which is what was just checked.
    """
    from batch_pickem.pushes import outcome as grade_leg

    vals = (candidates or {}).get(_leg_key(leg))
    if not vals or len(vals) < 2:
        return None

    verdicts = {grade_leg(v, float(leg.get("line") or 0),
                          _side(leg.get("side")), leg.get("stat") or "")
                for v in vals}
    return vals[0] if len(verdicts) == 1 else None


def _leg_value(leg: dict, outcomes: dict, by_date: dict | None,
               candidates: dict | None = None) -> float | None:
    """This leg's actual value: by its OWN game date first, then the slate's.

    The date-keyed lookup is preferred because it is the exact one -- the leg
    says which day it is played and the index says what happened that day. The
    slate-keyed fallback carries every entry recorded before game_date was
    stamped (pre-2026-10-06), where the slate date is all there is.

    No window search, deliberately. 105 legs in the existing archive would
    resolve from a forward scan, but 76 others match two to four dates apiece --
    MLB regulars, who play almost daily -- and there is nothing in a stored leg
    to tell those apart. Grading one against the wrong box score would put a
    wrong number into the one record whose value is that it was fixed before the
    outcome. Those entries stay ungradeable, which is the honest answer.
    """
    if by_date:
        d = leg.get("game_date")
        if d:
            value = by_date.get((*_leg_key(leg), d))
            if value is not None:
                return value

    exact = outcomes.get(_leg_key(leg))
    if exact is not None:
        return exact

    # LAST, and only when the verdict cannot differ. See _agreed_value.
    return _agreed_value(leg, candidates)


def settle(entry: dict, outcomes: dict, by_date: dict | None = None,
           candidates: dict | None = None) -> dict:
    """Grade one entry. `outcomes` maps (key, stat) -> the player's ACTUAL VALUE.

    KEYED ON PLAYER AND STAT, NOT ON THE LINE, and that is what makes a promo
    entry gradeable. The first version matched (key, stat, line) against a
    `graded_legs` row and read its `over_hit`, which meant an entry could only
    settle if the board had carried that exact line -- so a flash sale, whose
    whole point is a line no book offers, could never settle. Measured
    2026-09-30: promo 0 of 6, WNBA 0 of 2, Dota2 0 of 1, and I wrote that those
    sections "can never settle". That was wrong.

    The actual value does not depend on the line. Matthew Stafford threw 327
    yards on 2026-09-22 and `graded_legs` carries that same 327.0 against every
    one of the eight lines the board offered. So taking the VALUE and computing
    the hit here grades any line, including one that was never on the board.

    IT IS ALSO STRICTLY SAFER than the line match it replaces. That version
    existed to stop a recommendation settling against a DIFFERENT offer's
    `over_hit`, which is line-dependent. A value is a fact about the game rather
    than about the offer, so the failure mode it guarded against cannot occur.

    NO LOOKAHEAD IS INTRODUCED, which is the question to ask of any grading that
    skips `graded_legs`'s pre-game guard. That guard exists because a board row
    priced after first pitch is not a prediction. Here the PREDICTION IS THE
    PAPER ENTRY, written at 17:25 before the games; nothing about reading the
    outcome afterwards can leak backwards into it.

    WHAT EACH STATUS MEANS, because the distinction between "lost" and "cannot
    be graded" is the one that decides whether a rate means anything:

      ungradeable  at least one leg has no outcome in the archive. The entry is
                   NOT a loss -- it is unknown, and counting unknowns as losses
                   is how a coverage gap turns into a fake losing record.
      void         every leg that could be graded pushed. Stake returned.
      lost         any graded leg missed. All-must-hit, so one miss ends it --
                   INCLUDING when other legs have no outcome yet. A loss needs
                   one fact, not all of them.
      won          every leg hit or pushed, and at least one hit.
    """
    from batch_pickem.pushes import outcome as grade_leg

    legs = json.loads(entry["legs_json"])
    graded, pushed, missed = 0, 0, 0
    for leg in legs:
        value = _leg_value(leg, outcomes, by_date, candidates)
        if value is None:
            continue
        graded += 1
        # batch_pickem.pushes.outcome already knows which stats are integer
        # valued and can therefore land exactly on a whole-number line. Calling
        # it rather than comparing here keeps one push rule in the codebase.
        got = grade_leg(value, float(leg.get("line") or 0),
                        _side(leg.get("side")), leg.get("stat") or "")
        if got == "push":
            pushed += 1
        elif got != "win":
            missed += 1

    # A MISS DECIDES THE ENTRY BEFORE COMPLETENESS DOES, and these two checks
    # were in the other order for no reason but the order they were written in.
    #
    # The docstring above has said "lost: any graded leg missed. All-must-hit,
    # so one miss ends it" since this function was first written, and the code
    # asked "are all the legs graded?" first -- so an entry with one leg known
    # MISSED and one leg unknown was reported as "cannot be graded" when it was
    # already lost. Nothing about the unknown leg can rescue it: there is no
    # flex rung here, every leg must hit, and `entry_ev` ("any loss kills the
    # entry") and `entry_multiplier_after_pushes` ("the trailing zeros mean it
    # pays NOTHING if that leg loses") both price it that way.
    #
    # Measured on the archive 2026-10-07: 29 of 73 ungradeable entries already
    # had a missed leg -- 24 of them 3-leg entries with 2 of 3 known, 5 with 1
    # of 3. Grading goes 94/175 (54%) -> 123/175 (70%) on data already on disk.
    #
    # NO NEW RISK, and that is worth being explicit about because this moves a
    # verdict onto incomplete information. "Lost" needs ONE fact, not all of
    # them, and every fact used here is one the old code had already computed
    # and then discarded. The ambiguous-date legs stay safe for the same reason
    # they were safe before: _leg_value only returns a value for them when
    # _agreed_value has checked the verdict is identical on every candidate
    # date, so a miss derived that way is a miss on any reading of the leg.
    if missed:
        return {"status": "lost", "graded_legs": graded, "pushed": pushed,
                "payout": 0.0}
    # Still incomplete and nothing has missed: an unknown leg can still lose,
    # so this is genuinely unknown rather than a push-only void.
    if graded < len(legs):
        return {"status": "ungradeable", "graded_legs": graded,
                "pushed": pushed, "payout": None}

    from batch_pickem.pushes import entry_multiplier_after_pushes

    mult = entry_multiplier_after_pushes(len(legs), pushed)
    if pushed == len(legs):
        # Every leg voided: the entry never resolved and the stake comes back.
        return {"status": "void", "graded_legs": graded, "pushed": pushed,
                "payout": 1.0}
    return {"status": "won", "graded_legs": graded, "pushed": pushed,
            "payout": float(mult or 0.0)}


def _side(side: str) -> str:
    """Normalise to what batch_pickem.pushes.outcome expects.

    The two recommenders spell the same thing four ways -- "Over"/"Under" from
    Elixir, "MORE"/"LESS" from the batch report -- and `outcome` compares
    `side == "over"` exactly. An unrecognised spelling falling through to the
    under branch would silently grade every over as its own complement, which is
    the failure this project has already made once with `over_hit`.
    """
    s = (side or "").strip().lower()
    return "over" if s in ("over", "more", "o") else "under"


def _leg_key(leg: dict) -> tuple:
    """(player, stat). NO LINE -- see settle()."""
    from shared.names import name_key

    return (leg.get("key") or name_key(leg.get("player", "")),
            (leg.get("stat") or "").lower())


def outcome_index(slate_date: str) -> dict:
    """(key, stat) -> the player's ACTUAL VALUE for that stat, for one slate.

    THE VALUE, NOT A GRADED ROW, and that is the change that made promo entries
    gradeable. `graded_legs` holds one row per OFFERED LINE and they all carry
    the same `value` -- Stafford's 327 passing yards appears against all eight
    lines the board listed on 2026-09-22. So a value index grades any line,
    including a flash sale's 0.5, which no book ever quoted and which therefore
    had no row to match.

    MAX(value) rather than an arbitrary pick: the rows agree by construction, and
    an aggregate makes that explicit instead of depending on which row SQLite
    happens to return last.

    Falls back to `outcomes` for nothing: this deliberately reads `graded_legs`
    rather than `outcomes` directly, because graded_legs already carries the
    player NAME and the board's own stat spelling. Going to `outcomes` would
    require resolving name -> player_id and stat -> stat_key here, duplicating
    identity resolution that shared/identity.py already owns.
    """
    from shared.names import name_key

    idx = {}
    for r in db.connect().execute(
            "SELECT player, stat, MAX(value) AS value FROM graded_legs "
            "WHERE game_date = ? GROUP BY player, stat", (slate_date,)):
        if r["value"] is not None:
            idx[(name_key(r["player"] or ""), (r["stat"] or "").lower())] = \
                float(r["value"])
    return idx


def _leg_dates(entries: list[dict], slate_date: str) -> set[str]:
    """Every game_date the given entries' legs carry, plus the slate itself."""
    dates = {slate_date}
    for e in entries:
        try:
            for leg in json.loads(e["legs_json"]):
                d = leg.get("game_date")
                if d:
                    dates.add(d)
        except Exception:                           # noqa: BLE001
            continue
    return dates


def outcome_index_by_date(dates) -> dict:
    """(key, stat, game_date) -> the player's ACTUAL VALUE.

    The date is part of the key ON PURPOSE. Merging several days into a plain
    (key, stat) index would be wrong in exactly the case this exists for: an MLB
    player appears on nearly every date in any window, so a merged index would
    grade one day's leg against another day's box score. Keeping the date in the
    key means a leg is graded by the game it was actually placed on, or not at
    all.
    """
    from shared.names import name_key

    dates = sorted({d for d in dates if d})
    if not dates:
        return {}

    placeholders = ",".join("?" for _ in dates)
    idx = {}
    for r in db.connect().execute(
            "SELECT player, stat, game_date, MAX(value) AS value "
            f"FROM graded_legs WHERE game_date IN ({placeholders}) "
            "GROUP BY player, stat, game_date", dates):
        if r["value"] is not None:
            idx[(name_key(r["player"] or ""), (r["stat"] or "").lower(),
                 r["game_date"])] = float(r["value"])

    # THEN `outcomes`, FOR WHAT graded_legs CANNOT REACH.
    #
    # graded_legs is the board JOINED to the box scores -- one row per OFFERED
    # LINE -- so a prop the board stopped carrying, or whose row never got
    # written, has no entry here even though the box score itself is on disk.
    # `outcomes` is the raw box score, 205,608 rows against graded_legs' 173,980.
    #
    # Measured 2026-10-07: of 50 still-unknown legs, 5 had their value sitting
    # in `outcomes` for exactly the date the leg named. Two of them DECIDED
    # their entry -- DJ Lagway threw 4 pass TDs against an Under 1.5, Makai
    # Lemon had 27 receiving yards against an Over 35.5 -- so without this they
    # would have been retired as unresolvable while the archive held the answer.
    #
    # graded_legs STILL WINS where it has a row, deliberately: it carries the
    # board's own stat spelling and has already passed the pre-game guard, so
    # it is the better-attested of two agreeing sources. This only fills gaps.
    #
    # The join is by name slug, because `outcomes` keys on player_id
    # ("cfb:drew_wagner") and a leg knows only a name. name_key() of the
    # de-slugged id is the same key the rest of this module uses, verified
    # against the archive: "drew_wagner" -> "drew wagner", "ha_seong_kim" ->
    # "ha kim", matching name_key("Ha-Seong Kim"). stat_key needs no mapping at
    # all -- it is already the lowercase spelling a leg carries.
    #
    # REFUSE-ON-COLLISION, same rule as everywhere else here: player_id carries
    # a league prefix and a name does not, so two leagues can hold the same
    # name. If two distinct player_ids answer the same (name, stat, date) with
    # DIFFERENT values there is nothing in the leg to choose between them, and
    # the leg stays ungradeable rather than being graded against a coin flip.
    seen: dict = {}
    for r in db.connect().execute(
            "SELECT o.player_id, o.stat_key, o.value, o.game_id "
            "FROM outcomes o WHERE o.value IS NOT NULL"):
        gid = (r["game_id"] or "").split(":")
        if len(gid) < 3 or gid[1] not in set(dates):
            continue
        pid = r["player_id"] or ""
        slug = (pid.split(":", 1)[1] if ":" in pid else pid).replace("_", " ")
        k = (name_key(slug), (r["stat_key"] or "").lower(), gid[1])
        if k in idx:                     # graded_legs already answered this
            continue
        prev = seen.get(k)
        if prev is None:
            seen[k] = (pid, float(r["value"]))
        elif prev[0] != pid and prev[1] != float(r["value"]):
            seen[k] = (None, None)       # collision: two players, two answers

    for k, (pid, value) in seen.items():
        if pid is not None:
            idx[k] = value

    return idx


def apply_settlement(entry_id: int, result: dict) -> None:
    con = db.connect()
    with db.write_lock:
        con.execute(
            "UPDATE paper_entries SET status=?, graded_legs=?, pushed=?, "
            "payout=?, settled_ts=? WHERE entry_id=?",
            (result["status"], result["graded_legs"], result["pushed"],
             result["payout"], time.time(), entry_id))
        con.commit()


def settle_slate(slate_date: str) -> dict:
    """Settle every unresolved entry for one slate. Returns a tally.

    Includes entries previously marked ungradeable -- see pending(). `resolved`
    counts the ones that got a real verdict THIS pass, which is the number worth
    watching as coverage arrives: a slate can sit at 0 resolved for a day and
    then settle in full once settle_espn has run.
    """
    rows = pending(slate_date)
    if not rows:
        return {"slate": slate_date, "settled": 0}
    idx = outcome_index(slate_date)
    # THE DATES THE LEGS THEMSELVES NAME, which are not always the slate's. See
    # _with_game_date: the board carries future-week postings, so a Saturday
    # entry regularly holds a Sunday NFL leg whose outcome is filed under the
    # Sunday. Looking only at the slate left those permanently ungradeable with
    # the answer sitting in the archive.
    by_date = outcome_index_by_date(_leg_dates(rows, slate_date))
    candidates = outcome_candidates(rows, slate_date)
    tally: dict = {"slate": slate_date, "settled": 0, "won": 0, "lost": 0,
                   "void": 0, "ungradeable": 0, "resolved": 0, "retried": 0}
    for e in rows:
        was = e.get("status")
        r = settle(e, idx, by_date, candidates)
        apply_settlement(e["entry_id"], r)
        tally["settled"] += 1
        tally[r["status"]] += 1
        if was == "ungradeable":
            tally["retried"] += 1
        if r["status"] != "ungradeable":
            tally["resolved"] += 1
    return tally


UNRESOLVABLE = "unresolvable"


def unresolvable_entries(today: str | None = None) -> list[dict]:
    """Ungradeable entries that can never become gradeable, with the reason.

    WHY A FOURTH STATE EXISTS AT ALL. `ungradeable` means "the archive holds no
    outcome for at least one leg YET", and pending() therefore retries it on
    every settle pass -- correctly, because settle_espn and backfill widen
    coverage daily. But a leg recorded before 2026-10-06 carries no game_date,
    and the only thing that could ever supply one is a `board` row for that
    player and stat, which the batch prunes every run. Once the board no longer
    has it AND the date window has closed, no future pass can change the answer.
    Measured 2026-10-07: 22 of 175 entries, every one of them retried on every
    pass forever.

    IT IS NOT A VERDICT AND MUST NEVER BE COUNTED LIKE ONE. by_section's
    `settled` count and pnl()'s filter both list won/lost/void explicitly, so
    these rows stay in `recorded` and out of the return -- grade% keeps
    reporting what the archive genuinely could not settle, which is the number
    that stops an unmeasurable section reading as a fine one. Deleting the rows
    instead would drive grade% to 100% by construction and quietly make the
    metric meaningless.

    THE WINDOW CONDITION IS THE SAFETY. Inside PAPER_DATE_WINDOW_D of the slate
    a board row for that leg may still arrive, so an entry is only retired once
    that window has passed -- otherwise this would retire entries whose date was
    about to become available.
    """
    import datetime

    today = today or datetime.date.today().isoformat()
    cutoff = (datetime.date.fromisoformat(today)
              - datetime.timedelta(days=PAPER_DATE_WINDOW_D)).isoformat()

    out = []
    for e in pending():
        if e.get("status") != "ungradeable" or (e["slate_date"] or "") >= cutoff:
            continue
        stuck = []
        for leg in json.loads(e["legs_json"]):
            if leg.get("game_date"):
                continue
            # ABSENT, not merely ambiguous -- see board_date_candidates. A leg
            # the board still lists on two dates is one discriminator short of
            # gradeable and must keep being retried.
            if not board_date_candidates(leg.get("player") or "",
                                         leg.get("stat") or "",
                                         e["slate_date"]):
                stuck.append(leg)
        if stuck:
            out.append({"entry_id": e["entry_id"], "slate_date": e["slate_date"],
                        "source": e["source"], "section": e["section"],
                        "undatable_legs": len(stuck), "n_legs": e["n_legs"],
                        "players": [l.get("player") for l in stuck]})
    return out


def retire_unresolvable(today: str | None = None,
                        dry_run: bool = False) -> dict:
    """Mark the entries unresolvable_entries() names. Reversible; idempotent."""
    rows = unresolvable_entries(today)
    if not dry_run and rows:
        con = db.connect()
        with con:
            con.executemany(
                "UPDATE paper_entries SET status = ? WHERE entry_id = ?",
                [(UNRESOLVABLE, r["entry_id"]) for r in rows])
    return {"retired": len(rows), "entries": rows, "dry_run": dry_run}


def reopen_unresolvable() -> int:
    """Put every retired entry back to `ungradeable` so it is retried again.

    The counterpart that makes retiring safe to do: if coverage arrives from a
    direction this did not anticipate -- a board re-import, a new outcome feed
    -- one call undoes the whole thing and the next settle pass picks them up.
    """
    con = db.connect()
    with con:
        cur = con.execute(
            "UPDATE paper_entries SET status = 'ungradeable' WHERE status = ?",
            (UNRESOLVABLE,))
    return cur.rowcount


# A SLATE NEEDS THIS LONG BEFORE ITS ROI MEANS ANYTHING.
#
# AN UNSETTLED ENTRY IS NOT A RANDOM ONE, and that is what makes a fresh ROI
# misleading rather than merely noisy. An all-must-hit entry is LOST the moment
# one leg is known to have missed; it is WON only when EVERY leg has an outcome.
# So while coverage is still arriving, the graded set fills up with losses first
# and the winners sit in `ungradeable` waiting for their last leg.
#
# Measured 2026-10-11 over 256 entries, win rate by how long the slate had had:
#
#     slate age    graded   win rate
#     0-1 days         29       6.9%
#     2-3 days         19      10.5%
#     4-7 days         59      11.9%
#     8+ days          87      16.1%
#
# Monotonic, which is the signature. Cutting at two days moves the whole-sample
# figure from -30.4% on 194 entries to -25.5% on 165, and the win rate stops
# climbing after it (14.0%, 14.4%, 14.5% at 3, 4 and 5 days), so two days buys
# most of the correction while keeping most of the sample.
#
# THIS MATTERS MOST FOR EXACTLY THE QUESTION AN AGENT WOULD ASK. "Did the change
# I made yesterday help?" reads today's slates, where the bias is at its worst --
# a 6.9% win rate against a mature 14%. A loop that judged pricing changes on
# same-day paper results would reject every one of them.
SETTLE_MATURITY_D = 2.0


def pnl(source: str | None = None, section: str | None = None,
        days: float = 365.0, min_entries: int = 1,
        trigger: str | None = None,
        maturity_d: float = SETTLE_MATURITY_D) -> dict:
    """Return per unit staked, over SETTLED entries only.

    UNGRADEABLE ENTRIES ARE EXCLUDED FROM BOTH SIDES, not counted as losses.
    They are a coverage fact, and folding them in would make the record look
    worse the less of the board the archive can grade -- rewarding narrow
    coverage with a flattering number.

    ENTRIES TOO YOUNG TO HAVE SETTLED ARE EXCLUDED TOO, for the opposite
    reason: including them does not flatter the record, it libels it. See
    SETTLE_MATURITY_D. `maturity_d=0` restores the old behaviour for a caller
    that genuinely wants today.

    `unresolved_live` is the honest health warning on the number: entries still
    ungradeable in the same window whose every KNOWN leg hit, so each one is
    still capable of winning. They are not in `roi` and they are not lost; a
    reader who wants a bound needs to know how many there are.
    """
    since = time.time() - days * 86400
    where = ["placed_ts >= ?", "status IN ('won','lost','void')"]
    args: list = [since]
    if maturity_d:
        where.append("julianday('now') - julianday(slate_date) >= ?")
        args.append(maturity_d)
    if source:
        where.append("source = ?")
        args.append(source)
    if section:
        where.append("section = ?")
        args.append(section)
    if trigger:
        where.append("COALESCE(trigger, 'push') = ?")
        args.append(trigger)

    rows = [dict(r) for r in db.connect().execute(
        f"SELECT stake, payout, status, slate_date FROM paper_entries "
        f"WHERE {' AND '.join(where)}", args)]
    if len(rows) < min_entries:
        return {"entries": len(rows), "ready": False, "maturity_d": maturity_d,
                "why": f"{len(rows)} settled entries; {min_entries} needed"}

    staked = sum(r["stake"] for r in rows)
    returned = sum((r["payout"] or 0.0) * r["stake"] for r in rows)
    slates = len({r["slate_date"] for r in rows})
    # STILL LIVE, NOT STILL LOSING. Same filters, same window, but the
    # ungradeable ones -- and only those whose every graded leg hit, because an
    # entry already carrying a miss is a loss the archive has not finished
    # writing down rather than an open question.
    # `args` is reused UNCHANGED, which is safe for one specific reason worth
    # stating: the status clause is the only one carrying no placeholder, so
    # replacing it leaves every remaining `?` in its original position.
    live_where = [w for w in where if "status IN" not in w]
    live_where.append("status = 'ungradeable'")
    live = db.connect().execute(
        f"SELECT COUNT(*) FROM paper_entries WHERE {' AND '.join(live_where)}",
        args).fetchone()[0]

    return {
        "entries": len(rows),
        "slates": slates,
        "won": sum(1 for r in rows if r["status"] == "won"),
        "lost": sum(1 for r in rows if r["status"] == "lost"),
        "void": sum(1 for r in rows if r["status"] == "void"),
        "staked": round(staked, 2),
        "returned": round(returned, 2),
        "roi": round(returned / staked - 1.0, 4) if staked else None,
        "maturity_d": maturity_d,
        "unresolved": live,
        "ready": True,
    }


def by_source(days: float = 365.0) -> list[dict]:
    """batch vs elixir, in money.

    THE COMPARISON push_comparisons AND run/shadow.py CANNOT MAKE. The first
    records that the two disagreed and never says who was right; the second
    answers in LEGS, which does not convert to a return. They also differ
    structurally rather than by a ranking tweak -- Elixir prices off live book
    quotes for the sports it streams, batch off a once-daily match across every
    league -- so on 2026-09-30 Elixir offered three NHL/WNBA entries and batch
    three MLB postseason ones. A leg comparison of those is mostly a comparison
    of which leagues each could see; an entry comparison is a comparison of
    whether either made money.

    They also quote different multipliers for the same size: batch reads 6.0x
    from POWER_MULT, Elixir 5.5x. Each entry carries the breakeven it was
    actually shown, so the returns are on each recommender's own terms.
    """
    out = []
    for r in db.connect().execute(
            "SELECT source, COUNT(*) AS total, "
            "SUM(status IN ('won','lost','void')) AS settled "
            "FROM paper_entries GROUP BY source"):
        d = pnl(source=r["source"], days=days)
        d["source"] = r["source"]
        d["recorded"] = r["total"]
        d["gradeable_pct"] = (round(100.0 * (r["settled"] or 0) / r["total"], 1)
                              if r["total"] else 0.0)
        out.append(d)
    return sorted(out, key=lambda d: (d.get("roi") is None, d.get("roi") or 0))


def by_trigger(days: float = 365.0) -> list[dict]:
    """The daily push against the simulated bettor, never merged.

    See the `trigger` column comment: these answer different questions, and one
    combined ROI over both would report the maximum of many draws as though it
    were a single recommendation -- the `max_by(line_edge)` failure again.
    """
    out = []
    for r in db.connect().execute(
            "SELECT COALESCE(trigger, 'push') AS trigger, COUNT(*) AS total, "
            "SUM(status IN ('won','lost','void')) AS settled "
            "FROM paper_entries GROUP BY 1"):
        d = pnl(trigger=r["trigger"], days=days)
        d["trigger"] = r["trigger"]
        d["recorded"] = r["total"]
        d["gradeable_pct"] = (round(100.0 * (r["settled"] or 0) / r["total"], 1)
                              if r["total"] else 0.0)
        out.append(d)
    return sorted(out, key=lambda d: d["trigger"])


def by_section(days: float = 365.0) -> list[dict]:
    """ROI per section, with how much of each section can be graded at all.

    `gradeable_pct` IS NOT A DETAIL. Measured 2026-09-30 on the first eighteen
    recorded entries: `edge` graded 4 of 6, `promo` 0 of 6, WNBA 0 of 2, Dota2
    0 of 1, elixir 0 of 3.

    THE FIRST EXPLANATION FOR THAT WAS WRONG, and it is worth keeping because it
    was convincing: a flash sale's whole point is a line no book offers, and
    settlement matched the exact line, so promo looked structurally unsettleable
    and this docstring said "never will". Grading against the player's actual
    value fixed it -- see settle(). It unlocked ZERO legs in this sample, which is
    the honest result: 33 of the 34 unmatched legs had no outcome recorded for
    that player on that date, so the flash line was never the binding constraint
    here. It would have been the moment coverage improved.

    So the record sees ONE section, and it is not a random one: the sections it
    cannot see are where the largest claimed EVs live. A suppression rule reading
    ROI alone would therefore only ever punish the section that has evidence,
    while the unmeasurable ones ran unchecked -- precisely backwards. Reporting
    coverage beside the return makes "we do not know about promo" visible instead
    of implied.

    EVERY section is listed, including ones with nothing settled, for the same
    reason: a section absent from this table reads as fine.
    """
    out = []
    for r in db.connect().execute(
            "SELECT source, section, COUNT(*) AS total, "
            "SUM(status IN ('won','lost','void')) AS settled "
            "FROM paper_entries GROUP BY source, section"):
        d = pnl(source=r["source"], section=r["section"], days=days)
        d["source"], d["section"] = r["source"], r["section"]
        d["recorded"] = r["total"]
        d["gradeable_pct"] = (round(100.0 * (r["settled"] or 0) / r["total"], 1)
                              if r["total"] else 0.0)
        out.append(d)
    return sorted(out, key=lambda d: (d.get("roi") is None, d.get("roi") or 0))


def today() -> str:
    return datetime.date.today().isoformat()


def calibration(days: float = 60.0, min_entries: int = 10) -> list[dict]:
    """What each recommender CLAIMED against what it returned.

    THE ONLY ORACLE THIS PROJECT HAS for a pricing decision. fence.py keeps
    agents out of pricing, devigging, payouts, tiers and correlation on the
    stated grounds that those have no oracle -- "a wrong change looks exactly
    like an improvement". A forward paper record is the thing that could change
    that: every entry was fixed before its games, so claimed EV against
    realised return is a check no backtest can fake.

    IT IS NOT STRONG ENOUGH TO ADJUDICATE ONE YET, and the number says so
    rather than the prose. Measured 2026-10-11, `shortlist` claimed +16.5% and
    returned -31.6% over 171 entries, which reads damning until the 35 still
    ungradeable entries are bounded: every KNOWN leg in all 35 hit, so the true
    figure lies in [-43.2%, +58.7%] -- an interval that CONTAINS the claim.
    That is why `unresolved` travels with every row here. A gap is evidence
    when the interval excludes the claim, and until then it is a prompt to
    collect more, which is what the intraday scans are for.

    `claimed` is the mean of ev_claimed over the same settled rows, so the two
    numbers describe the same entries rather than two different populations.
    """
    out = []
    for source, trigger in db.connect().execute(
            "SELECT DISTINCT source, COALESCE(trigger,'push') t "
            "FROM paper_entries ORDER BY source, t"):
        d = pnl(source=source, trigger=trigger, days=days,
                min_entries=min_entries)
        if not d.get("ready"):
            continue
        row = db.connect().execute(
            "SELECT AVG(ev_claimed) ev FROM paper_entries WHERE source=? "
            "AND COALESCE(trigger,'push')=? AND status IN ('won','lost','void') "
            "AND julianday('now') - julianday(slate_date) >= ?",
            (source, trigger, SETTLE_MATURITY_D)).fetchone()
        claimed = row["ev"] if row and row["ev"] is not None else None
        out.append({
            "source": source, "trigger": trigger,
            "entries": d["entries"], "won": d["won"], "lost": d["lost"],
            "claimed": round(claimed, 4) if claimed is not None else None,
            "realized": d["roi"],
            "gap": (round(d["roi"] - claimed, 4)
                    if claimed is not None and d["roi"] is not None else None),
            "unresolved": d["unresolved"],
            "maturity_d": d["maturity_d"],
        })
    return out
