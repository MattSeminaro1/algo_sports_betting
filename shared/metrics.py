"""A tiny time-series store, so observability can show TRENDS and not snapshots.

WHY THIS EXISTS
---------------
`runs` records one row per job execution, which answers "did it run and how
long did it take". It cannot answer:

    is the archive still growing, or did it flatline four days ago?
    are we scraping fewer board rows than last week?
    has the stream's event rate halved?
    is the database growing faster than the disk can take?

Those are the questions that catch a slow failure -- the kind where every job
exits 0 and the numbers quietly stop moving. The graded archive silently went
to zero for two days and every job reported ok the whole time. A chart of
`graded_legs` over time would have shown a cliff on the first day.

DESIGN
------
One narrow table: (name, ts, value). No labels, no cardinality management, no
retention policy beyond a prune. Prometheus solves a problem this does not
have -- dozens of services, millions of series, a scrape protocol -- and would
mean another daemon on a box that runs one job.

A sample is a number at a moment. Everything else is a query.

WHAT IS SAMPLED, AND WHY NOT EVERYTHING
---------------------------------------
Counts that should MONOTONICALLY GROW, plus a few rates. A metric is worth
sampling when its flatlining is a bug you would otherwise not notice for days.
Sampling something that legitimately goes up and down teaches you to ignore
the chart.
"""

from __future__ import annotations

import math
import time

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics(
    name  TEXT NOT NULL,
    ts    REAL NOT NULL,
    value REAL NOT NULL,
    PRIMARY KEY(name, ts)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_metrics_ts ON metrics(ts);
"""

db.register(_SCHEMA)

# Sampled hourly. Each is a count that should only ever grow, or a freshness
# age that should stay small -- so a flat line or a rising age is a fault,
# which is what makes them worth a chart.
SAMPLES: dict[str, str] = {
    # The number this whole project exists to produce. Its cliff is the one
    # that went unnoticed for two days.
    "graded_legs": "SELECT COUNT(*) FROM graded_legs",
    "outcomes": "SELECT COUNT(*) FROM outcomes",
    "closing_lines": "SELECT COUNT(*) FROM closing_lines",
    "games": "SELECT COUNT(*) FROM games",
    "players": "SELECT COUNT(*) FROM players",
    "board_rows": "SELECT COUNT(*) FROM board",
    # HOW MUCH OF THE BOARD THE LIVE PATH HAS RE-TOUCHED since the last scrape.
    #
    # Read this as a SAWTOOTH, not a score. batch_pickem/scrape.py upserts the
    # entire board with source="scrape", so every 17:00 run resets this to ~0
    # and the browser extension plus BoardLive's websocket deltas rebuild it
    # through the evening. A threshold alert on the LEVEL would therefore fire
    # every single day at 17:01, which is why nothing alerts on it -- the shape
    # over time is the signal, and that belongs in Grafana.
    #
    # What a human can act on is a rebuild that never starts: the extension
    # only captures while a PrizePicks tab is open, so a flat-zero evening
    # means nobody opened one. run.watchdog's check_live_capture watches for
    # exactly that, and deliberately not for "the number is low".
    "board_live_pct":
        "SELECT 100.0 * SUM(CASE WHEN source='live' THEN 1 ELSE 0 END) "
        "/ NULLIF(COUNT(*), 0) FROM board",
    "board_live_rows":
        "SELECT SUM(CASE WHEN source='live' THEN 1 ELSE 0 END) FROM board",
    # Leagues, not rows: one /projections fetch converts a whole league at
    # once, so this counts how many the live path has actually reached --
    # 1 means a single tab sat on one league all evening, which is the normal
    # failure and invisible in the percentage alone.
    "board_live_leagues":
        "SELECT COUNT(DISTINCT league) FROM board WHERE source='live'",
    "quotes": "SELECT COUNT(*) FROM quotes",
    "entries": "SELECT COUNT(*) FROM entries",
    "identity_conflicts": "SELECT COUNT(*) FROM identity_conflicts",
    # Ages, in hours. These SHOULD stay low; a sawtooth that stops resetting is
    # a job that stopped running.
    "board_age_h":
        "SELECT (strftime('%s','now') - MAX(updated)) / 3600.0 FROM board",
    "outcomes_age_h":
        "SELECT (strftime('%s','now') - MAX(ingest_ts)) / 3600.0 FROM outcomes",
    "closing_age_h":
        "SELECT (strftime('%s','now') - MAX(observed_ts)) / 3600.0 "
        "FROM closing_lines",
    "entries_age_h":
        "SELECT (strftime('%s','now') - MAX(ingest_ts)) / 3600.0 FROM entries",
    # NOT a stream heartbeat, despite an earlier comment here saying so.
    # `quotes` was written by an ON-DEMAND odds fetch from the Python UI's
    # scan path (pickem_ui -> quotestore.upsert), retired 2026-09-16, so
    # nothing writes it now and this only grows. Useful, but it sat under a Grafana panel titled
    # "the stream's heartbeat" reading 17 hours stale while two real streams
    # were writing every few seconds. The streams are sampled separately
    # below, from the event log.
    "odds_fetch_age_h":
        "SELECT (strftime('%s','now') - MAX(ingest_ts)) / 3600.0 FROM quotes",
    # Is the model measurable yet? Every count above says the pipeline is
    # alive; none of them say whether anything it produces is any good. This
    # is the sample size behind that question, and it is the one number worth
    # watching fill: below MIN_GAMES every calibration figure is descriptive,
    # and a flat line here means the two halves of the join are not meeting.
    "calibration_games":
        "SELECT COUNT(DISTINCT game_id) FROM v_closing_lines "
        "WHERE line_match = 1 AND fair_prob_over IS NOT NULL "
        "AND value IS NOT NULL",
    "calibration_legs":
        "SELECT COUNT(*) FROM v_closing_lines "
        "WHERE line_match = 1 AND fair_prob_over IS NOT NULL "
        "AND value IS NOT NULL",
    # Standard tier should be a coin flip. Drift away from 0.5 is either an
    # edge or a grading bug, and both are worth seeing on a chart.
    "standard_over_rate":
        "SELECT AVG(over_hit) FROM graded_legs "
        "WHERE tier = 'standard' AND is_push = 0",
    # Health of the machine itself.
    "db_mb": "SELECT page_count * page_size / 1048576.0 FROM "
             "pragma_page_count(), pragma_page_size()",
    "runs_failed_24h":
        "SELECT COUNT(*) FROM runs WHERE status='failed' "
        "AND started_ts > strftime('%s','now') - 86400",
    "runs_orphaned":
        "SELECT COUNT(*) FROM runs WHERE status='running' "
        "AND started_ts < strftime('%s','now') - 10800",
}


def record(name: str, value: float, ts: float | None = None) -> None:
    """One sample. Never raises -- a metrics write must not break a job."""
    try:
        con = db.connect()
        with db.write_lock:
            con.execute("INSERT OR REPLACE INTO metrics VALUES(?,?,?)",
                        (name, ts if ts is not None else time.time(),
                         float(value)))
            con.commit()
    except Exception:  # noqa: BLE001
        pass


def sample_all(ts: float | None = None) -> dict:
    """Take one reading of every metric. Returns {name: value}.

    A query that fails is skipped rather than aborting the sweep: a missing
    table on a half-built install should cost one series, not all of them.
    """
    from shared import (accountstore, boardstore, identity,  # noqa: F401
                        linestore, outcomestore, quotestore, runlog)

    ts = time.time() if ts is None else ts
    con = db.connect()
    out: dict = {}
    for name, sql in SAMPLES.items():
        try:
            row = con.execute(sql).fetchone()
        except Exception:  # noqa: BLE001
            continue
        if row is None or row[0] is None:
            continue
        out[name] = float(row[0])

    # The streams, which are NOT in SQLite. The event log is hive-partitioned
    # JSONL on disk, so a stream's only health signal cannot be sampled by a
    # query -- and Grafana reads SQLite, so without this the dashboards can
    # never show whether a stream is alive. One series per venue because they
    # fail independently: parlayapi has been quiet for two days while
    # kalshi_weather and nws write every few seconds, and a single pooled
    # "stream age" would report the freshest and hide the dead one.
    #
    # `streams_late` counts only SUPERVISED venues past twice their own
    # interval, because one global threshold makes any venue on a slower
    # cadence permanently over -- a flat 1 meaning "as configured", and an
    # alert that never clears is an alert nobody reads. (parlayapi was the
    # example until 2026-09-07, when "algo - stream" started supervising it.)
    # GUARDED PER VENUE, not once around the loop. It used to be the latter,
    # so the "one bad venue must not cost the sweep" promise was the opposite
    # of what the code did: one malformed event line raised out of
    # venue_freshness and killed every series here at once -- while Grafana's
    # unbounded "ORDER BY ts DESC LIMIT 1" kept showing the last good value,
    # green because measurement had stopped rather than because anything was
    # healthy.
    try:
        from shared import eventlog

        venues = eventlog.venue_freshness()
    except Exception:  # noqa: BLE001
        venues = []

    live = late = 0
    counted = 0
    for v in venues:
        try:
            # A venue whose partitions hold nothing readable reports an
            # INFINITE age. It is genuinely late and counted as such, but no
            # age series is written: SQLite would store Inf and every panel
            # and axis downstream would inherit it.
            if math.isfinite(v["age_h"]):
                out[f"stream_age_h.{v['venue']}"] = v["age_h"]
            # The venue's OWN interval, so a panel can show age against what
            # that venue is supposed to do rather than against one number that
            # fits none of them. Absent for an unsupervised venue -- there is
            # no expectation to miss, and emitting a 0 would read as one.
            if v["supervised"] and v["expected_every_s"]:
                out[f"stream_expect_h.{v['venue']}"] = v["expected_every_s"] / 3600.0
            live += v["age_h"] <= STREAM_LIVE_MAX_H
            late += v["late"]
            counted += 1
        except Exception:  # noqa: BLE001 -- this venue only
            continue
    # Only when at least one venue was read. Writing 0/0 from an empty sweep
    # would be indistinguishable from "nothing is late", which is the reading
    # that must never be produced by a failure.
    if counted:
        out["streams_live"] = float(live)
        out["streams_late"] = float(late)

    # THE WRITE FAILURE IS RAISED, NOT SWALLOWED.
    #
    # This was `except Exception: pass`, and on 2026-09-05 it hid a live
    # outage: every sweep computed its 27 series and stored none of them,
    # because a connection elsewhere held the write lock and SQLITE_BUSY does
    # not clear on its own. Reads were fine, so nothing looked wrong -- and
    # Grafana's panels are "ORDER BY ts DESC LIMIT 1" with no time bound, so
    # they kept serving the last good values. Forty-five minutes of green
    # dashboards over a system that had stopped measuring itself.
    #
    # Sampling failures are exactly what the sampler exists to notice, so this
    # propagates: run/sample_metrics.py runs inside runlog.track(), which
    # marks the run failed, which the doctor and the job-health view already
    # report. Individual QUERIES still fail soft above -- one missing table
    # should cost one series -- but losing the whole sweep must be loud.
    # A sweep that produced NOTHING is a failure, not an empty result. Every
    # individual query fails soft, so `out` is only empty when all of them
    # failed at once -- and `if out:` alone let that exit 0 with no row
    # written and no complaint, which is the same silence this function was
    # just fixed for.
    if not out:
        raise RuntimeError(
            "metrics sweep produced no samples at all -- every query failed")
    with db.write_lock:
        con.executemany(
            "INSERT OR REPLACE INTO metrics VALUES(?,?,?)",
            [(n, ts, v) for n, v in out.items()])
        con.commit()
    return out


def last_write_age_s() -> float | None:
    """Seconds since the newest sample of any series, or None if empty.

    The health of the measuring system itself. Every other metric can look
    perfect while this one is hours old, because a stale series and a series
    that stopped being written are indistinguishable downstream.
    """
    row = db.connect().execute("SELECT MAX(ts) FROM metrics").fetchone()
    return None if not row or row[0] is None else time.time() - row[0]


def series(name: str, hours: float = 168.0) -> list[tuple[float, float]]:
    since = time.time() - hours * 3600
    return [(r[0], r[1]) for r in db.connect().execute(
        "SELECT ts, value FROM metrics WHERE name=? AND ts >= ? ORDER BY ts",
        (name, since))]


def latest() -> dict:
    return {r[0]: r[1] for r in db.connect().execute(
        "SELECT name, value FROM metrics m WHERE ts = "
        "(SELECT MAX(ts) FROM metrics WHERE name = m.name)")}


# A series must actually SPAN most of the window before its flatness means
# anything. Three samples taken within four hours cannot show that a number has
# not moved in two days, and saying so anyway produces an alarm that fires on
# every fresh install -- which is how people learn to ignore alarms.
MIN_SPAN_FRACTION = 0.8

# A stream quiet for longer than this is not streaming, whatever its process
# list says. One hour is generous for feeds that normally write every few
# seconds; it is set to catch a dead feed rather than a slow minute.
STREAM_LIVE_MAX_H = 1.0


def flatlined(name: str, hours: float = 48.0) -> bool:
    """Has this stopped moving?

    The specific failure worth alerting on: every job exits 0 and the number
    quietly stops changing. A count that has not moved in two days is either a
    dead pipeline or a metric that should never have been sampled.

    Returns False when the history does not cover the window. That is not the
    same as "it is fine" -- it is "this cannot be known yet", and `flat_status`
    reports the difference for anything that needs to tell them apart.
    """
    return flat_status(name, hours)["flat"]


def flat_status(name: str, hours: float = 48.0) -> dict:
    """flatlined(), with the reason -- including 'not enough history'."""
    pts = series(name, hours)
    if len(pts) < 3:
        return {"flat": False, "known": False, "samples": len(pts),
                "span_h": 0.0, "why": f"only {len(pts)} sample(s)"}
    span_h = (pts[-1][0] - pts[0][0]) / 3600.0
    if span_h < hours * MIN_SPAN_FRACTION:
        return {"flat": False, "known": False, "samples": len(pts),
                "span_h": span_h,
                "why": (f"history covers {span_h:.1f}h of the {hours:.0f}h "
                        f"window -- too short to call it stalled")}
    vals = [v for _ts, v in pts]
    flat = max(vals) == min(vals)
    return {"flat": flat, "known": True, "samples": len(pts),
            "span_h": span_h,
            "why": (f"unchanged at {vals[-1]:g} across {len(pts)} samples "
                    f"over {span_h:.1f}h" if flat
                    else f"moved {min(vals):g} to {max(vals):g}")}


def prune(keep_days: float = 400.0) -> int:
    cutoff = time.time() - keep_days * 86400
    con = db.connect()
    with db.write_lock:
        n = con.execute("DELETE FROM metrics WHERE ts < ?", (cutoff,)).rowcount
        con.commit()
    return n
