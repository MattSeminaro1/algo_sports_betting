"""SQL views: the correct joins, so ad-hoc queries cannot get them wrong.

WHY VIEWS AND NOT A README
--------------------------
The join from a board line to what happened carries a clause that decides
whether the answer means anything:

    b.updated < CAST(strftime('%s', g.commence_time) AS REAL)

A board row refreshed DURING a game was priced against an outcome that had
already occurred. Omit that and every hit rate you compute is inflated by
lines read after the fact -- and nothing looks wrong, because the arithmetic is
correct and the numbers are plausible. It is the single easiest way to lie to
yourself with this database.

Anyone exploring will write `SELECT * FROM board JOIN outcomes` and get a
contaminated answer. So the join is a VIEW: query `v_graded_legs` and the
clause is already there. The correct thing is also the easy thing.

The CAST is load-bearing too -- `board.updated` is REAL and `strftime('%s')`
returns TEXT, so without it the comparison is silently false for every row and
you get zero results rather than wrong ones.

WHAT IS DELIBERATELY NOT HERE
-----------------------------
Push semantics. `over_hit` below is `value > line`, which is right for the
half-point lines that are most of the board. At a whole-number line PrizePicks
has asymmetric over/under rules that live in batch_pickem.pushes.outcome() --
too subtle to restate in SQL, and restating it wrong in two places is worse
than having it in one. `is_push` flags those rows so a query can exclude them
or hand them to Python.
"""

from __future__ import annotations

from shared import (boardstore, db, identity, linestore,  # noqa: F401
                    outcomestore, runlog)

# Imported above purely for their side effect: each module registers its
# tables, and a view over a table that does not exist yet fails to create.

_VIEWS = """
-- Every board line joined to what actually happened, with lines priced after
-- first pitch excluded. THE view -- start here.
CREATE VIEW IF NOT EXISTS v_graded_legs AS
SELECT
    b.projection_id,
    b.league,
    b.player,
    b.player_id,
    t.name              AS team,
    b.stat,
    b.stat_key,
    b.line,
    b.tier,
    o.value,
    o.source            AS outcome_source,
    CASE WHEN o.value > b.line THEN 1 ELSE 0 END          AS over_hit,
    CASE WHEN o.value = b.line THEN 1 ELSE 0 END          AS is_push,
    g.game_id,
    g.commence_time,
    date(g.commence_time)                                  AS game_date,
    b.updated                                              AS board_seen_ts
FROM board b
JOIN outcomes o ON o.player_id = b.player_id
               AND o.game_id  = b.game_id
               AND o.stat_key = b.stat_key
JOIN games g   ON g.game_id = b.game_id
LEFT JOIN players p ON p.player_id = b.player_id
LEFT JOIN teams   t ON t.team_id  = p.team_id
WHERE b.player_id IS NOT NULL
  AND b.game_id  IS NOT NULL
  AND b.updated < CAST(strftime('%s', g.commence_time) AS REAL);

-- The book's closing number beside the result. line_match=1 rows are the only
-- ones where fair_prob_over is a probability AT the line offered.
CREATE VIEW IF NOT EXISTS v_closing_lines AS
SELECT
    c.game_id,
    date(g.commence_time)                        AS game_date,
    c.player_id,
    p.name                                       AS player,
    c.stat_key,
    c.book_line,
    c.pp_line,
    c.pp_tier,
    c.fair_prob_over,
    c.n_books,
    c.dispersion,
    c.line_match,
    o.value,
    CASE WHEN o.value > c.book_line THEN 1 ELSE 0 END      AS over_hit,
    ABS(COALESCE(c.pp_line, c.book_line) - c.book_line)    AS line_gap
FROM closing_lines c
JOIN outcomes o ON o.game_id = c.game_id AND o.player_id = c.player_id
               AND o.stat_key = c.stat_key
LEFT JOIN games   g ON g.game_id = c.game_id
LEFT JOIN players p ON p.player_id = c.player_id;

-- Readable identity, so a query never has to join three tables to print a name.
CREATE VIEW IF NOT EXISTS v_players AS
SELECT p.player_id, p.name, p.league, t.name AS team, t.abbr_key AS team_abbr
FROM players p LEFT JOIN teams t ON t.team_id = p.team_id;

CREATE VIEW IF NOT EXISTS v_games AS
SELECT g.game_id, g.league, g.commence_time, date(g.commence_time) AS game_date,
       g.status, a.name AS away_team, h.name AS home_team,
       COALESCE(a.name,'?') || ' @ ' || COALESCE(h.name,'?') AS matchup
FROM games g
LEFT JOIN teams h ON h.team_id = g.home_team_id
LEFT JOIN teams a ON a.team_id = g.away_team_id;

-- The board as it stands, for games that have not started. What is bettable
-- right now, rather than what has been graded.
CREATE VIEW IF NOT EXISTS v_board_open AS
SELECT b.projection_id, b.league, b.player, b.player_id, b.team, b.stat,
       b.line, b.tier, b.status, b.start_time, b.game_id, b.updated
FROM board b
WHERE b.start_time > strftime('%Y-%m-%dT%H:%M:%SZ', 'now');

-- Job executions, readable. A 'running' row older than an hour is a job that
-- was killed mid-flight -- reboot, closed lid, OOM -- and nothing else in the
-- system notices those, because the job never got far enough to complain.
CREATE VIEW IF NOT EXISTS v_runs AS
SELECT run_id, job, host, status,
       datetime(started_ts, 'unixepoch', 'localtime') AS started,
       ROUND(duration_s, 2)                           AS seconds,
       error,
       metrics,
       ROUND((strftime('%s','now') - started_ts) / 3600.0, 1) AS age_h
FROM runs;

-- Per job over the last fortnight: does it run, does it fail, is it slowing
-- down. p50 and max rather than a mean, because one retrying scrape drags an
-- average somewhere no individual run has ever been.
CREATE VIEW IF NOT EXISTS v_job_health AS
SELECT job,
       COUNT(*)                                        AS runs,
       SUM(status = 'failed')                          AS failures,
       SUM(status = 'running')                         AS orphans,
       ROUND(AVG(duration_s), 2)                       AS mean_s,
       ROUND(MAX(duration_s), 2)                       AS max_s,
       datetime(MAX(started_ts), 'unixepoch', 'localtime') AS last_run,
       ROUND((strftime('%s','now') - MAX(started_ts)) / 3600.0, 1) AS age_h
FROM runs
WHERE started_ts >= strftime('%s','now') - 14*86400
GROUP BY job;

-- One row per slate date: how much was collected and how much was gradeable.
CREATE VIEW IF NOT EXISTS v_coverage_by_date AS
SELECT game_date,
       COUNT(*)                        AS graded_legs,
       COUNT(DISTINCT game_id)         AS games,
       COUNT(DISTINCT player_id)       AS players,
       SUM(over_hit)                   AS overs,
       ROUND(AVG(over_hit), 4)         AS over_rate
FROM v_graded_legs
GROUP BY game_date;
"""

db.register(_VIEWS)

# name -> one-line description, for `python -m run.query --list`.
VIEWS = {
    "v_graded_legs": "board lines joined to results, lookahead-safe. START HERE",
    "v_closing_lines": "book closing consensus beside the actual result",
    "v_players": "player_id -> name, league, team",
    "v_games": "game_id -> readable matchup and date",
    "v_board_open": "board rows whose games have not started yet",
    "v_coverage_by_date": "legs, games and over-rate per slate date",
    "v_runs": "every job execution: duration, status, metrics",
    "v_job_health": "per job over 14d: runs, failures, orphans, timing",
}
