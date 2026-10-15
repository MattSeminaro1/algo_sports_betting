"""One row per job execution: when, how long, what it produced, what broke.

WHY, WHEN THERE ARE ALREADY LOG FILES
-------------------------------------
data/logs/ holds text. Answering "is settlement slower than it was last week",
"which job fails most", or "did anything run at all after the reboot" means
grepping across files and eyeballing timestamps -- so nobody asks, and the
answers go unnoticed for weeks. The 403 that left a stale board for two days
was visible in a log the whole time.

A table makes those questions queryable, which is the difference between
observability and archaeology.

Not to be confused with the agent daemon's old WORK QUEUE (shared/jobs.py, removed 2026-09-16)
-- instructions waiting to be carried out. This is the record of what actually
ran.

THE START ROW IS WRITTEN IMMEDIATELY
------------------------------------
`status` begins as 'running' and is only updated at the end. A job killed by a
reboot, an OOM or a closed laptop therefore leaves a 'running' row that never
completes -- and that orphan IS the signal. A design that wrote one row at the
end would record nothing at all for exactly the failures worth knowing about.

THERE ARE THREE WAYS TO END, NOT TWO
------------------------------------
'ok', 'failed', and 'declined' -- a job that deliberately refused to act
because a precondition it does not own was unmet. `Run.decline` carries the
argument for why neither of the other two words would do; the short version is
that the coverage audit's refusal to commit over somebody's uncommitted work
was recorded 'failed' and paged a human twice for a guard working correctly.

IT MUST NEVER BREAK THE JOB IT MEASURES
---------------------------------------
Every write here is wrapped. A locked database or a full disk degrades this to
silence; it does not take down the scrape. Observability that can fail its
subject is worse than none, because it adds a failure mode to buy a metric.

HOST IS RECORDED
----------------
The pipeline is moving from a laptop to a mini PC, and for a while both may
have run. "Which machine produced this row" stops being guesswork.
"""

from __future__ import annotations

import json
import sys
import socket
import time
import traceback

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(
    run_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    job        TEXT NOT NULL,
    host       TEXT,
    started_ts REAL NOT NULL,
    ended_ts   REAL,
    duration_s REAL,
    status     TEXT NOT NULL,     -- running | ok | failed | declined
    error      TEXT,
    metrics    TEXT               -- JSON object, job-specific
);
CREATE INDEX IF NOT EXISTS ix_runs_job ON runs(job, started_ts);
CREATE INDEX IF NOT EXISTS ix_runs_started ON runs(started_ts);
"""

db.register(_SCHEMA)

# ONE WORD FOR THE THIRD OUTCOME: the status value, `Run.decline`,
# v_job_health's column and runlog.summary()'s key all say `declined`. A view
# reporting `declined` over rows whose status is `skipped` is exactly the
# drift this file keeps having to undo -- see orphan_clause_sql() for the
# previous round of it.
RUNNING, OK, FAILED, DECLINED = "running", "ok", "failed", "declined"

# An error message is for a human reading a table on a phone. The traceback
# lives in the log file; this is the headline.
MAX_ERROR_CHARS = 400

# WHAT KIND OF THING EACH JOB IS, because they fail in ways that look nothing
# alike and a single "last run" column cannot express both:
#
#   batch    runs once on a schedule. ABSENCE is the failure -- a batch that
#            has not run today is broken even though nothing errored.
#   stream   holds a connection and should always be live. Its failure is
#            SILENCE, measured in seconds since the last event, and its "last
#            run" is meaningless because it never stops.
#   service  a long-running process. Its failure is not listening on a port;
#            see doctor.check_services.
#   agent    an LLM run. Cadences vary from a weekly sweep to a 10-minute
#            heartbeat, and cost -- not absence -- is the usual thing to watch,
#            so it must NOT be judged by the batch freshness rule.
#
# Defined HERE rather than in the UI because Grafana and Datasette read SQLite
# directly and cannot call Python. shared/views.py builds a CASE expression
# from this dict, so the dashboards and the page classify jobs from one source
# instead of two that drift.
#
# EVERY NAME IN agents.registry.AGENTS MUST APPEAR HERE, and the omission is
# silent: DEFAULT_KIND is "batch", so an agent left out is filed as a batch job
# and then judged by the batch rule. That is not theoretical -- when the other
# four agents went on a schedule (412ed66) only `analyst` and `coverage_audit`
# were listed, so the weekly `writer` sat at 61h and counted itself into the
# "batch job stale > 26h" stat on the Grafana pipeline dashboard, which reads
# `WHERE kind = 'batch' AND age_h > 26`. A weekly agent is not a late batch.
# tests/test_agent_visibility.py::test_every_agent_has_a_job_kind drives its
# parametrize off the registry so the next agent added cannot repeat it.
JOB_KIND = {
    # `daily` is the 17:00 PrizePicks scan -- batch_pickem.daily via
    # run_daily.cmd. It had NO ENTRY HERE and no track() call at all, so the
    # one job every job below it depends on was the only one absent from
    # v_job_health. See the entry point of batch_pickem/daily.py for what that
    # cost on 2026-10-02.
    "daily": "batch",
    "sync_games": "batch", "settle_outcomes": "batch",
    "snapshot_lines": "batch", "compact_events": "batch",
    "digest": "batch", "backup": "batch", "account_batch": "batch",
    "coverage_audit": "agent", "backfill": "batch", "watchdog": "batch",
    "sample_metrics": "batch", "merge_teams": "batch",
    "settle_espn": "batch", "push_compare": "batch", "poll_board": "batch",
    # THE PAPER JOBS HAD NO ENTRY AND NO track() CALL, so all three were absent
    # from v_job_health entirely -- the same hole `daily` was in above, found
    # the same way (23 scheduled tasks, 22 job names in the run log). Nothing
    # else would have noticed: run/digest.py reads paperstore's P&L each
    # morning, which shows a NUMBER, and a number that stops moving because
    # --settle died looks exactly like a number that stops moving because
    # nothing graded.
    #
    # Three names, not one, because the cadences differ and a single freshness
    # rule cannot judge both: --auto is hourly, --record and --settle are once a
    # day. Same reason settle_outcomes and settle_espn are separate.
    "paper_auto": "batch", "paper_record": "batch", "paper_settle": "batch",
    # The intraday batch scans' bettor -- see run/paper.py --batch-auto. Its own
    # name because its cadence is the scan schedule, not paper_record's daily one.
    "paper_batch_auto": "batch",
    "analyst": "agent", "agent_daemon": "agent",
    "sre": "agent", "writer": "agent", "streaming": "agent", "pm": "agent",
    "stream": "stream", "collect": "stream",
}

DEFAULT_KIND = "batch"

# HOW OLD A 'running' ROW HAS TO BE BEFORE IT IS AN ORPHAN.
#
# A job running RIGHT NOW is not a failure -- tests/test_runlog.py pins that for
# orphans() below, and v_job_health broke it anyway. The view counted
# SUM(status = 'running') with no grace at all, so every job was reported as
# carrying an orphan for exactly as long as it was working: on 2026-10-02 at
# 07:00:05 the health table showed `sre runs=7 orphans=1` three seconds into a
# healthy run that went on to finish. That is the same table whose `failures`
# column people read to decide whether to go looking, so a column that fires on
# every in-flight run teaches them to ignore the row.
#
# FOUR THRESHOLDS FOR ONE WORD, before this constant existed: no grace at all
# in v_job_health and in summary() below, 3600 in orphans() and in
# run/query.py's `orphans` example, and 10800 in run/digest.py, run/watchdog.py
# and the Grafana pipeline panel. So the table, the hand-typed query, the
# morning push and the alert each answered "is anything orphaned" differently,
# and the one that answered loudest was the one with no threshold.
#
# Three hours is the figure the ALERTING paths already used, so adopting it
# everywhere changes no alert that fires today. It is also the only one with
# real headroom: run/coverage_audit.py's DECIDE_TIMEOUT_S is 45 minutes and
# run_tests() adds up to 900s after it, so a HEALTHY audit can hold a 'running'
# row for an hour, and settle_outcomes has legitimately taken 1117s.
#
# Defined HERE, beside JOB_KIND, for the same reason: orphan_clause_sql() below
# hands it to shared/views.py, so Datasette and Python cannot disagree.
# THE GRAFANA 'Killed mid-run' PANEL STILL CARRIES ITS OWN `- 10800` --
# dashboard JSON cannot call Python, and pointing it at v_job_health instead
# would silently narrow it to that view's 14-day window. It agrees with this
# number today; if this number changes, that panel is the one place that has to
# be edited by hand.
#
# phx/.../board_live/agents.ex keeps a SEPARATE one-hour bound, and that is not
# drift: it decides whether to render a live spinner for the five agents on the
# Agents tab, whose hardest ceiling is the analyst's 30-minute timeout. A
# spinner wants the tighter bound; an alert wants the looser one.
ORPHAN_MIN_AGE_S = 3 * 3600


def orphan_clause_sql(started_col: str = "started_ts") -> str:
    """`ORPHAN_MIN_AGE_S` as SQL, for a view that cannot call Python."""
    return (f"(status = 'running' AND {started_col} < "
            f"strftime('%s','now') - {int(ORPHAN_MIN_AGE_S)})")


def kind_case_sql(col: str = "job") -> str:
    """`JOB_KIND` as a SQL CASE, so a view can carry the classification.

    Job names are dict keys defined in this file, not user input, but they are
    quote-escaped anyway: a name with an apostrophe would otherwise end the
    string literal and produce a syntax error at schema-registration time,
    which fails the whole database rather than one view.
    """
    whens = "\n".join(
        f"            WHEN '{job.replace(chr(39), chr(39) * 2)}' "
        f"THEN '{kind}'"
        for job, kind in sorted(JOB_KIND.items()))
    return f"CASE {col}\n{whens}\n            ELSE '{DEFAULT_KIND}' END"


def _host() -> str:
    try:
        return socket.gethostname()
    except Exception:  # noqa: BLE001
        return "?"


class Run:
    """A single execution. Use `track()` rather than constructing directly."""

    def __init__(self, job: str):
        self.job = job
        self.run_id: int | None = None
        self.started = time.time()
        self._metrics: dict = {}
        self._failure: str | None = None
        self._declined: str | None = None

    def metric(self, key: str, value) -> None:
        """Record a number worth trending. Called freely; nothing is written
        until the run ends, so a metric costs nothing while the job is hot."""
        self._metrics[key] = value

    def update(self, **kw) -> None:
        self._metrics.update(kw)

    def fail(self, error: str) -> None:
        """Record this run as failed WITHOUT raising.

        For work that reports its failure by RETURN VALUE instead of by
        exception. `agents.claude_cli.ask_privileged` is the reason this
        exists: it returns `(False, why)` for a timeout, a rate limit, a
        max-turns stop and a missing CLI, deliberately, because its callers
        each hold their own recovery. `track` marks a run failed only on an
        exception, so every one of those outcomes was recorded `ok`.

        Measured: run 1206, sre, 2026-09-28 16:37:39 -- 0.1s, cost_usd null,
        status `ok`, and the report it wrote was one line, "claude CLI not
        found". v_job_health showed sre 2 runs / 0 failures that day. The
        analyst is the only agent whose failures ever appeared there, and the
        only reason is that the read-only `ask` raises where this one returns.
        """
        self._failure = (error or "").strip() or "failed"

    def decline(self, why: str) -> None:
        """Record that this run DECLINED TO ACT on purpose. Not a fault.

        THE THIRD OUTCOME, and the run log had only two. A job that refuses to
        do its work because a precondition it does not own is unmet has not
        failed and has not succeeded, and both of the available words lie about
        it in a direction that costs something:

          'failed' -- v_job_health.failures and watchdog.check_job_failures
                      count it, so a guard doing its job pages a human. On
                      2026-10-02 and 2026-10-04 run/coverage_audit.py refused
                      to patch over a human's uncommitted work -- correctly,
                      twice -- and the second refusal tripped
                      "coverage_audit failed 2x in 3 days" and dispatched an
                      unattended SRE run to find a bug that did not exist.
          'ok'     -- nothing counts it, so the audit can decline every morning
                      for a week while the health table says it is fine. That
                      is 83efc59's bug ("an agent whose CLI never ran was
                      recorded ok") wearing a different hat, and it is the
                      worse of the two: a false alarm wastes a run, silence
                      loses the job.

        So: a distinct status, excluded from the failure counts, and watched by
        watchdog.check_jobs_declined -- which fires on the SECOND decline in
        three days, because declining once is a Tuesday and declining twice is
        something nobody has cleared.

        `fail()` WINS over this if both are called. A run that says it both
        declined and failed, failed.
        """
        self._declined = (why or "").strip() or "declined"

    # -- lifecycle, all failure-swallowing on purpose --

    def _begin(self) -> None:
        try:
            con = db.connect()
            with db.write_lock:
                cur = con.execute(
                    "INSERT INTO runs(job, host, started_ts, status) "
                    "VALUES(?,?,?,?)",
                    (self.job, _host(), self.started, RUNNING))
                self.run_id = cur.lastrowid
                con.commit()
        except Exception:  # noqa: BLE001 -- never break the job being measured
            self.run_id = None

    def _finish(self, status: str, error: str | None) -> None:
        if self.run_id is None:
            return
        try:
            now = time.time()
            con = db.connect()
            with db.write_lock:
                con.execute(
                    """UPDATE runs SET ended_ts=?, duration_s=?, status=?,
                                       error=?, metrics=?
                       WHERE run_id=?""",
                    (now, now - self.started, status,
                     (error or "")[:MAX_ERROR_CHARS] or None,
                     json.dumps(self._metrics, default=str), self.run_id))
                con.commit()
        except Exception as e:  # noqa: BLE001
            # SWALLOWED, BUT NOT SILENTLY. Never breaking the job being
            # measured is the right contract -- a run log that can fail a
            # working job is worse than no run log. Saying nothing is not:
            # a failure here leaves the row at `running` forever, and the
            # only thing that ever notices is the orphan watchdog, a day or
            # more later, pointing at a job that actually succeeded.
            #
            # That is exactly how sync_lineups spent two days orphaned after
            # closing the thread-local connection out from under this UPDATE.
            print(f"runlog: could not close run {self.run_id} for "
                  f"{self.job} ({type(e).__name__}: {e}) -- it will show as "
                  f"an orphan", file=sys.stderr)


class track:
    """Context manager recording one run.

        with runlog.track("settle_outcomes") as run:
            ...
            run.metric("values", 5586)

    An exception is recorded as failed and then RE-RAISED. Swallowing it would
    make the run log a place where errors go to be hidden, which is the
    opposite of the point.

    A job that finished normally but knows it failed calls `run.fail(why)` --
    see `Run.fail` for the agent runs that were recorded `ok` without it.

    A job that DECLINED TO ACT -- a precondition it does not own was unmet --
    calls `run.decline(why)` and may still exit non-zero; see `Run.decline` for
    the two correct refusals that were recorded `failed` and paged a human.
    """

    def __init__(self, job: str):
        self.run = Run(job)

    def __enter__(self) -> Run:
        self.run._begin()
        return self.run

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            if self.run._failure:
                self.run._finish(FAILED, self.run._failure)
            elif self.run._declined:
                self.run._finish(DECLINED, self.run._declined)
            else:
                self.run._finish(OK, None)
        elif (self.run._failure is None and self.run._declined
                and issubclass(exc_type, SystemExit)):
            # A DECLINE STILL EXITS NON-ZERO, and SystemExit is how a job says
            # so -- run_coverage_audit.cmd returns the code and Task Scheduler
            # records it, which must not change just because the run log now
            # has a word for this. So a decline() followed by SystemExit is the
            # decline, recorded as one.
            #
            # ONLY SystemExit. Any other exception after decline() means the job
            # crashed on its way out, and a crash beats a decline -- otherwise
            # this branch becomes a way to launder a real traceback into a
            # status nothing alerts on, which is the opposite of the point.
            self.run._finish(DECLINED, self.run._declined)
        else:
            # Last line first: "ScrapeError: HTTP 403 for ..." is the headline,
            # not the runpy frame at the top of the stack.
            lines = traceback.format_exception_only(exc_type, exc)
            self.run._finish(FAILED, "".join(lines).strip())
        return False   # never suppress


# ---------- reading ----------

def last(job: str) -> dict | None:
    """The most recent run of one job."""
    r = db.connect().execute(
        "SELECT * FROM runs WHERE job=? ORDER BY started_ts DESC LIMIT 1",
        (job,)).fetchone()
    return dict(r) if r else None


def recent(limit: int = 50, job: str | None = None) -> list[dict]:
    con = db.connect()
    if job:
        rows = con.execute(
            "SELECT * FROM runs WHERE job=? ORDER BY started_ts DESC LIMIT ?",
            (job, limit)).fetchall()
    else:
        rows = con.execute(
            "SELECT * FROM runs ORDER BY started_ts DESC LIMIT ?",
            (limit,)).fetchall()
    return [dict(r) for r in rows]


def summary(days: float = 14.0) -> list[dict]:
    """Per job: how often it ran, how often it failed, how long it takes.

    p50 and max rather than a mean: job durations are long-tailed -- one
    retrying scrape drags an average somewhere no individual run has ever
    been -- and the pair says both "normal" and "worst" without pretending
    the distribution is symmetric.
    """
    since = time.time() - days * 86400
    out = []
    con = db.connect()
    # The orphan clause, not SUM(status='running'): a job that is running right
    # now is not an orphan. This column has no production reader today -- the
    # digest takes its orphan list from orphans() instead -- which is exactly
    # why it was wrong: an untouched copy of the same query, waiting for the
    # next caller to trust it. v_job_health had the identical hole and IS read.
    for r in con.execute(
            f"""SELECT job,
                      COUNT(*)                              AS runs,
                      SUM(status='failed')                  AS failures,
                      SUM(status='declined')                AS declined,
                      SUM({orphan_clause_sql()})            AS orphans,
                      MAX(started_ts)                       AS last_start,
                      AVG(duration_s)                       AS mean_s,
                      MAX(duration_s)                       AS max_s
               FROM runs WHERE started_ts >= ?
               GROUP BY job ORDER BY last_start DESC""", (since,)):
        d = dict(r)
        durations = [x[0] for x in con.execute(
            "SELECT duration_s FROM runs WHERE job=? AND started_ts >= ? "
            "AND duration_s IS NOT NULL ORDER BY duration_s", (d["job"], since))]
        d["p50_s"] = durations[len(durations) // 2] if durations else None
        d["age_h"] = (time.time() - d["last_start"]) / 3600 if d["last_start"] else None
        # CARRIED HERE so callers do not have to re-derive it and get it wrong.
        # run/digest.py had its own STALE_JOB_H rule fed by this function and no
        # way to know a job's kind, so the WEEKLY writer was reported as "last
        # ran 3.1d ago" in the morning push -- the same false alarm f7c171e
        # fixed for the Grafana panel, in the adjacent representation that fix
        # did not reach. Exactly the drift CLAUDE.md is about.
        d["kind"] = JOB_KIND.get(d["job"], DEFAULT_KIND)
        out.append(d)
    return out


def orphans(min_age_s: float = ORPHAN_MIN_AGE_S) -> list[dict]:
    """Runs that started and never reported an end.

    Each one is a job that was killed mid-flight -- a reboot, a closed lid, an
    OOM. Nothing else in the system notices those, because the job never got
    far enough to complain.
    """
    cutoff = time.time() - min_age_s
    return [dict(r) for r in db.connect().execute(
        "SELECT * FROM runs WHERE status='running' AND started_ts < ? "
        "ORDER BY started_ts DESC", (cutoff,))]


def prune(keep_days: float = 180.0) -> int:
    """Runs are tiny, but unbounded growth is still growth."""
    cutoff = time.time() - keep_days * 86400
    con = db.connect()
    with db.write_lock:
        n = con.execute("DELETE FROM runs WHERE started_ts < ?",
                        (cutoff,)).rowcount
        con.commit()
    return n
