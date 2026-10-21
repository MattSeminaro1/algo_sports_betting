"""Which watchdog findings have already been said out loud, and when.

THE PROBLEM THIS SOLVES. run.watchdog had no memory at all: every run pushed
every current finding at priority=high. At one run a day that is survivable.
`identity_conflicts` has fired every night since 2026-09-11 unactioned, which
is eleven identical high-priority notifications for a thing nobody intends to
fix today -- and that is the daily cadence. Raising the feed check to every
five minutes without memory would mean 288 pushes a day, and the alerts would
stop being read entirely. This module is the prerequisite for any increase in
how often anything is checked.

WHY NOT REUSE shared.alerts. That table is keyed PRIMARY KEY(rule, key) and
means "this opportunity was already announced, never mention it again" -- the
right shape for a betting edge, which is an event. A watchdog finding is not
an event, it is a CONDITION: it starts, it persists, it eventually stops, and
each of those deserves different treatment. Fire-once-forever would tell you
the feed died and then never mention it again, including the next time.

THE FOUR TRANSITIONS, and the fourth is the one that earns trust:

  absent -> present   say it, immediately
  present -> present  stay quiet until this issue's own cooldown expires
  still present, long stay it again, louder, because it is not getting better
  present -> absent   SAY IT IS OVER, exactly once

An alerting system that never says "fixed" trains you to ignore it, because
every notification becomes homework of unknown size. The cleared message is
what makes a push worth opening.
"""

from __future__ import annotations

import time

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS watchdog_alerts(
    issue       TEXT PRIMARY KEY,  -- the finding's stable id, e.g. live_feed_stalled
    first_ts    REAL NOT NULL,     -- when this episode STARTED (not when last seen)
    last_seen_ts REAL NOT NULL,    -- most recent run that still found it
    last_sent_ts REAL NOT NULL,    -- most recent time we actually pushed
    sent_count  INTEGER NOT NULL   -- pushes THIS episode; resets when it clears
) WITHOUT ROWID;
"""
db.register(_SCHEMA)

# Per issue, because one number fits nothing. A stalled feed is losing ticks
# that cannot be recovered and is worth a nudge every half hour; low credits is
# a fact about the month that does not change between breakfast and lunch, and
# nagging hourly about it is how you learn to swipe the app away.
COOLDOWN_S = {
    "live_feed_stalled": 30 * 60,
    # Upstream and unfixable from here: say so, then every 2 hours, so a long
    # outage stays visible without a push every half hour.
    "parlayapi_down": 2 * 3600,
    "board_live_down": 15 * 60,
    # The board moves once a day, so nagging hourly about a missed scrape says
    # nothing new -- but it is losing the freshness every match depends on, so
    # it should not go a whole day unmentioned either.
    "board_stale": 4 * 3600,
    "credits_low": 24 * 3600,
    "identity_conflicts": 7 * 24 * 3600,
}
DEFAULT_COOLDOWN_S = 6 * 3600

# After this long unresolved, say it again regardless of cooldown and mark it
# escalated. Something wrong for half a day while you thought you had dealt
# with it is its own category of bad.
ESCALATE_AFTER_S = 12 * 3600


def cooldown_for(issue: str) -> float:
    return COOLDOWN_S.get(issue, DEFAULT_COOLDOWN_S)


def _row(issue: str):
    return db.connect().execute(
        "SELECT * FROM watchdog_alerts WHERE issue = ?", (issue,)
    ).fetchone()


def should_send(issue: str, now: float | None = None) -> tuple[bool, str]:
    """(send?, why). `why` is for the log, so a quiet run explains itself."""
    now = now or time.time()
    row = _row(issue)
    if row is None:
        return True, "new"
    age = now - row["last_sent_ts"]
    if now - row["first_ts"] >= ESCALATE_AFTER_S and age >= cooldown_for(issue):
        return True, f"unresolved {(now - row['first_ts']) / 3600:.0f}h"
    if age >= cooldown_for(issue):
        return True, f"cooldown {cooldown_for(issue) / 60:.0f}m elapsed"
    return False, f"suppressed {age / 60:.0f}m into {cooldown_for(issue) / 60:.0f}m cooldown"


def is_escalated(issue: str, now: float | None = None) -> bool:
    now = now or time.time()
    row = _row(issue)
    return bool(row and now - row["first_ts"] >= ESCALATE_AFTER_S)


def record_seen(issue: str, sent: bool, now: float | None = None) -> None:
    """Note that this issue is present, and whether we pushed about it."""
    now = now or time.time()
    row = _row(issue)
    with db.write_lock:
        con = db.connect()
        if row is None:
            con.execute(
                "INSERT INTO watchdog_alerts"
                "(issue, first_ts, last_seen_ts, last_sent_ts, sent_count)"
                " VALUES(?,?,?,?,?)",
                (issue, now, now, now if sent else 0.0, 1 if sent else 0),
            )
        else:
            con.execute(
                "UPDATE watchdog_alerts SET last_seen_ts = ?,"
                " last_sent_ts = CASE WHEN ? THEN ? ELSE last_sent_ts END,"
                " sent_count = sent_count + CASE WHEN ? THEN 1 ELSE 0 END"
                " WHERE issue = ?",
                (now, sent, now, sent, issue),
            )
        con.commit()


def take_resolved(present: set[str], now: float | None = None,
                  only: set[str] | None = None) -> list[dict]:
    """Issues that were present and are not any more, cleared as they're taken.

    Returns enough to write a useful "it's over" message: how long it lasted
    and how many times it nagged. Deleting in the same breath as reporting is
    deliberate -- a resolved notification that could be sent twice is just
    another way to be noisy.

    `only` scopes this to issues the CALLER actually checked, and leaving it
    out of a partial job would be a real bug: run.pulse looks at the live feed
    and nothing else, so without it a five-minute pulse run would cheerfully
    "resolve" a stale settlement it had never examined, and the daily watchdog
    would then re-raise it as new. Absence of evidence is not evidence of
    absence -- a job may only clear what it can see.
    """
    now = now or time.time()
    rows = db.connect().execute(
        "SELECT * FROM watchdog_alerts").fetchall()
    gone = [r for r in rows
            if r["issue"] not in present
            and (only is None or r["issue"] in only)]
    if not gone:
        return []
    out = [
        {
            "issue": r["issue"],
            "lasted_s": now - r["first_ts"],
            "sent_count": r["sent_count"],
            # Only worth announcing if we ever actually said it was broken.
            # Clearing something the user was never told about is noise about
            # noise.
            "announce": r["sent_count"] > 0,
        }
        for r in gone
    ]
    with db.write_lock:
        con = db.connect()
        con.executemany(
            "DELETE FROM watchdog_alerts WHERE issue = ?",
            [(r["issue"],) for r in gone],
        )
        con.commit()
    return out
