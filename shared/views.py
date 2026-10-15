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
                    metrics, movestore, outcomestore, pplinestore, quotestore,
                    runlog)

# Imported above purely for their side effect: each module registers its
# tables, and a view over a table that does not exist yet fails to create.

_VIEWS = """
-- Every board line joined to what actually happened, with lines priced after
-- first pitch excluded. THE view -- start here.
-- Reads the MATERIALISED archive, not a live join.
--
-- This was a join from `board` to `outcomes`, which was wrong in a way that
-- took two days to notice: `board` is a current-state cache, and every scrape
-- runs boardstore.prune() (DELETE ... WHERE updated < 36h). So each evening
-- deleted the rows the view stood on, and a query returning 31,521 legs one
-- day returned 0 the next -- while `outcomes` kept growing, which made the
-- health page look fine.
--
-- The lookahead clause now lives in outcomestore._MATERIALISE_SQL, applied
-- once when a leg is captured, rather than re-evaluated against a table whose
-- contents have since been deleted.
DROP VIEW IF EXISTS v_graded_legs;
CREATE VIEW v_graded_legs AS
SELECT projection_id, league, player, player_id, team, stat, stat_key,
       line, tier, value, outcome_source, over_hit, is_push,
       game_id, commence_time, game_date, board_seen_ts,
       -- `tier` alone is not the population. over_hit is the rate the OVER
       -- landed, which is the rate YOUR BET landed only where the over was
       -- takeable; demons split on this into 9.1% and 27.7%. Omitted here at
       -- first, as it was from GRADED_LEGS_SQL -- an explicit column list is
       -- a place a new column has to be remembered, three times over.
       wager_sides
FROM graded_legs;

-- The book's closing number beside the result. line_match=1 rows are the only
-- ones where fair_prob_over is a probability AT the line offered.
--
-- One outcome row per closing line, via __BEST_SOURCE__. `outcomes` is keyed
-- by SOURCE too -- two independent feeds observing one stat is the design, not
-- an accident -- so an unfiltered join emits a row per feed. Everything
-- downstream counts: v_calibration and calibration.buckets() report `legs`
-- beside `games` precisely so a reader can see a thin sample, and a leg
-- counted twice makes that column lie in the reassuring direction.
DROP VIEW IF EXISTS v_closing_lines;
CREATE VIEW v_closing_lines AS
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
               AND __BEST_SOURCE__
LEFT JOIN games   g ON g.game_id = c.game_id
LEFT JOIN players p ON p.player_id = c.player_id;

-- Readable identity, so a query never has to join three tables to print a name.
DROP VIEW IF EXISTS v_players;
CREATE VIEW v_players AS
SELECT p.player_id, p.name, p.league, t.name AS team, t.abbr_key AS team_abbr
FROM players p LEFT JOIN teams t ON t.team_id = p.team_id;

DROP VIEW IF EXISTS v_games;
CREATE VIEW v_games AS
SELECT g.game_id, g.league, g.commence_time, date(g.commence_time) AS game_date,
       g.status, a.name AS away_team, h.name AS home_team,
       COALESCE(a.name,'?') || ' @ ' || COALESCE(h.name,'?') AS matchup
FROM games g
LEFT JOIN teams h ON h.team_id = g.home_team_id
LEFT JOIN teams a ON a.team_id = g.away_team_id;

-- The board as it stands, for games that have not started. What is bettable
-- right now, rather than what has been graded.
DROP VIEW IF EXISTS v_board_open;
CREATE VIEW v_board_open AS
SELECT b.projection_id, b.league, b.player, b.player_id, b.team, b.stat,
       b.line, b.tier, b.status, b.start_time, b.game_id, b.updated
FROM board b
WHERE b.start_time > strftime('%Y-%m-%dT%H:%M:%SZ', 'now');

-- Job executions, readable. A 'running' row older than runlog.ORPHAN_MIN_AGE_S
-- (3h) is a job that was killed mid-flight -- reboot, closed lid, OOM -- and
-- nothing else in the system notices those, because the job never got far
-- enough to complain. Younger than that and it is simply still working; see
-- v_job_health's `orphans` below, which draws the line in the same place.
DROP VIEW IF EXISTS v_runs;
CREATE VIEW v_runs AS
SELECT run_id, job, __KIND_CASE__ AS kind, host, status,
       datetime(started_ts, 'unixepoch', 'localtime') AS started,
       ROUND(duration_s, 2)                           AS seconds,
       error,
       metrics,
       ROUND((strftime('%s','now') - started_ts) / 3600.0, 1) AS age_h
FROM runs;

-- Per job over the last fortnight: does it run, does it fail, is it slowing
-- down. p50 and max rather than a mean, because one retrying scrape drags an
-- average somewhere no individual run has ever been.
--
-- `orphans` was SUM(status = 'running'), which counts the run happening AS YOU
-- READ THE ROW. At 2026-10-02 07:00:05 this view reported `sre runs=7
-- orphans=1` three seconds into a run that finished normally -- a column beside
-- `failures` saying a job was killed mid-flight, about a job that was working.
-- The grace period is runlog.ORPHAN_MIN_AGE_S, substituted below, because an
-- orphan is a 'running' row that is OVERDUE and that threshold must be the same
-- number here, in runlog.orphans(), in the digest and in Grafana.
--
-- `declined` is a column of its own and NOT part of `failures`, which is the
-- whole point of runlog's third status: a job that refused to act because a
-- precondition it does not own was unmet has not failed. `failures` is what
-- watchdog.check_job_failures counts and what a human reads to decide whether
-- to go looking, and it reported 4 for coverage_audit when two of the four
-- were its dirty-tree guard working exactly as designed. Those two are here
-- instead -- still counted, still visible, just not called a fault. A decline
-- that REPEATS is watchdog.check_jobs_declined's job, because a job quietly
-- declining every morning is a real outage wearing a polite word.
DROP VIEW IF EXISTS v_job_health;
CREATE VIEW v_job_health AS
SELECT job,
       __KIND_CASE__                                   AS kind,
       COUNT(*)                                        AS runs,
       SUM(status = 'failed')                          AS failures,
       SUM(status = 'declined')                        AS declined,
       SUM(__ORPHAN__)                                 AS orphans,
       ROUND(AVG(duration_s), 2)                       AS mean_s,
       ROUND(MAX(duration_s), 2)                       AS max_s,
       datetime(MAX(started_ts), 'unixepoch', 'localtime') AS last_run,
       ROUND((strftime('%s','now') - MAX(started_ts)) / 3600.0, 1) AS age_h
FROM runs
WHERE started_ts >= strftime('%s','now') - 14*86400
GROUP BY job;

-- One row per slate date: how much was collected and how much was gradeable.
DROP VIEW IF EXISTS v_coverage_by_date;
CREATE VIEW v_coverage_by_date AS
-- One row per slate, so the rate column has to be a rate that MEANS something
-- at that grain. Pooled over_hit was 0.26-0.33 here: not the standard rate
-- (0.39-0.55), not demon (0.19-0.22), not goblin (0.63-0.67) -- a blend
-- describing no bet anyone can place, on a view people read to see whether
-- collection is healthy.
--
-- So the rate is standard-only, which is the tier the engine bets and the one
-- that should sit near 0.5. The tier counts sit beside it because a slate that
-- suddenly collects no standard legs is a scrape problem the volume column
-- alone would not show.
SELECT game_date,
       COUNT(*)                        AS graded_legs,
       COUNT(DISTINCT game_id)         AS games,
       COUNT(DISTINCT player_id)       AS players,
       SUM(tier = 'standard')          AS standard_legs,
       SUM(tier = 'demon')             AS demon_legs,
       SUM(tier = 'goblin')            AS goblin_legs,
       ROUND(AVG(CASE WHEN tier = 'standard' AND is_push = 0
                      THEN over_hit END), 4) AS standard_over_rate
FROM v_graded_legs
GROUP BY game_date;

-- Is any standard-tier stat NOT a coin flip?
--
-- The cheapest edge search available: no book, no closing line, so it runs on
-- the whole archive rather than the handful of games where a book quote
-- survives. A standard line is meant to be a 50/50, so a stat landing
-- consistently away from it is a soft line or a grading bug.
--
-- `z` counts GAMES, not legs. Legs inside one game share a pitcher, a park and
-- a game script; using legs would shrink the standard error by a factor of
-- five and turn a single afternoon into a finding.
--
-- As of writing it finds nothing -- every stat within one standard error of a
-- coin flip. That is a result, and the column to watch as slates accumulate.
DROP VIEW IF EXISTS v_stat_edge;
CREATE VIEW v_stat_edge AS
SELECT tier,
       stat_key,
       COUNT(*)                      AS legs,
       COUNT(DISTINCT game_id)       AS games,
       ROUND(AVG(over_hit), 4)       AS over_rate,
       ROUND((AVG(over_hit) - 0.5)
             / SQRT(0.25 / COUNT(DISTINCT game_id)), 3) AS z
FROM graded_legs
WHERE is_push = 0 AND stat_key IS NOT NULL
GROUP BY tier, stat_key;

-- Hit rate by tier AND by which sides the board allowed.
--
-- Splitting on wager_sides is not a refinement, it is the difference between a
-- number that means something and one that does not. `over_hit` is the rate
-- the OVER landed; that equals the rate YOUR BET landed only where the over
-- was takeable. Demons blended read 19.4% -- an average of an over-only
-- population at 9.1% and a both-sides population at 27.7%, which describes
-- neither half. Two thirds of the archive is demons.
--
-- `best_side_rate` is the over rate for a forced over, and the better of the
-- two sides where both were allowed. It is NOT an achievable return: which
-- side carries the demon payout is not in this data.
DROP VIEW IF EXISTS v_tier_sides;
CREATE VIEW v_tier_sides AS
SELECT tier,
       COALESCE(wager_sides, '(unknown)')  AS sides,
       CASE WHEN wager_sides = 'over' THEN 1 ELSE 0 END AS forced,
       COUNT(*)                            AS legs,
       COUNT(DISTINCT game_id)             AS games,
       ROUND(AVG(over_hit), 4)             AS over_rate,
       ROUND(CASE WHEN wager_sides = 'over' THEN AVG(over_hit)
                  ELSE MAX(AVG(over_hit), 1 - AVG(over_hit)) END, 4)
                                           AS best_side_rate
FROM graded_legs
WHERE is_push = 0
GROUP BY tier, sides;

-- Predicted probability against what happened, in 10-point bands.
--
-- `games` is the column that decides whether any row here means anything, and
-- it sits beside `legs` on purpose: legs inside one game share a pitcher, a
-- park and a game script, so 400 legs from 4 games is nearer four observations
-- than four hundred. A 16-point gap off four games has been reported by this
-- project before and it was weather.
--
-- line_match=1 only: a devigged probability is a probability AT ITS OWN LINE.
-- Grouped by TIER as well as band. Pooled, this sample is 72% demon while the
-- engine prices standard legs -- so a single calibration curve over it answers
-- a question about lines nothing bets. Filter pp_tier='standard' to get the
-- one that decides whether the pricing works.
DROP VIEW IF EXISTS v_calibration;
CREATE VIEW v_calibration AS
SELECT COALESCE(pp_tier, '(null)')     AS pp_tier,
       CAST(fair_prob_over * 10 AS INT) / 10.0 AS band,
       COUNT(*)                        AS legs,
       COUNT(DISTINCT game_id)         AS games,
       ROUND(AVG(fair_prob_over), 4)   AS predicted,
       ROUND(AVG(over_hit), 4)         AS observed,
       ROUND(AVG(over_hit) - AVG(fair_prob_over), 4) AS gap
FROM v_closing_lines
WHERE line_match = 1 AND fair_prob_over IS NOT NULL AND value IS NOT NULL
GROUP BY pp_tier, band;

-- The edge thesis: when the consensus disagrees with the PrizePicks line, does
-- its side land more often than IT ITSELF PREDICTED?
--
-- Read `excess`, not `book_side_hit`. The latter rises with disagreement by
-- construction -- a book 20 points off 0.5 is calling a near-certainty -- so
-- its gradient is arithmetic, not evidence. `excess` is what is left after the
-- book's own forecast is subtracted, and edge lives only there.
DROP VIEW IF EXISTS v_edge_test;
CREATE VIEW v_edge_test AS
SELECT COALESCE(pp_tier, '(null)') AS pp_tier,
       CASE
         WHEN ABS(fair_prob_over - 0.5) < 0.02 THEN 'under 2%'
         WHEN ABS(fair_prob_over - 0.5) < 0.05 THEN '2-5%'
         WHEN ABS(fair_prob_over - 0.5) < 0.10 THEN '5-10%'
         WHEN ABS(fair_prob_over - 0.5) < 0.20 THEN '10-20%'
         ELSE                                       'over 20%'
       END                             AS disagreement,
       COUNT(*)                        AS legs,
       COUNT(DISTINCT game_id)         AS games,
       ROUND(AVG(CASE WHEN fair_prob_over > 0.5 THEN over_hit
                      ELSE 1 - over_hit END), 4)   AS book_side_hit,
       ROUND(AVG(CASE WHEN fair_prob_over > 0.5 THEN fair_prob_over
                      ELSE 1 - fair_prob_over END), 4) AS book_said,
       ROUND(AVG(CASE WHEN fair_prob_over > 0.5 THEN over_hit
                      ELSE 1 - over_hit END)
             - AVG(CASE WHEN fair_prob_over > 0.5 THEN fair_prob_over
                        ELSE 1 - fair_prob_over END), 4) AS excess
FROM v_closing_lines
WHERE line_match = 1 AND fair_prob_over IS NOT NULL AND value IS NOT NULL
GROUP BY pp_tier, disagreement;

-- run.stream's per-sport self-report, at each sport's own latest window.
--
-- FROZEN, AND KEPT FOR THE SHAPE OF THE QUESTION. run.stream wrote every
-- `stream_rows.*` / `stream_useful_pct.*` series this view reads, and it
-- retired 2026-09-14; the newest sample is 2026-09-11, so the 35 rows below
-- are that day's and `age_m` runs to five figures. Nothing writes them now --
-- shared/metrics.py samples `stream_age_h.<venue>` off the event log instead,
-- which is a different question. Read /api/health or the Control tab for the
-- live answer, and do not build a check on this view without a writer first.
--
-- It was written against check_collector (run/doctor.py) and the UI's Streams
-- card, which judged the collector as ONE thing: "X/Y sockets carrying",
-- "parlayapi: live". Both shared the blind spot the venue check was already
-- retired for -- one busy sport hides every silent one behind an aggregate.
-- check_collector itself was removed 2026-09-14 with run.stream. The question
-- this asks per socket is still the right one: rows, closes, refused, resyncs,
-- and the two numbers that say whether the slot is EARNING its place
-- (player_rows, onboard) rather than just busy.
--
-- Each sport's OWN latest ts, not one shared ts for all: a sport the
-- collector dropped or benched stops getting new rows, and `age_m` on a
-- stale row is the signal that it left the sweep, not a bug in the join.
-- Safe because one sweep writes every family for a sport at one shared
-- timestamp (run.stream._record_window's `at`), so joining on `name` + `ts`
-- cannot cross two different windows.
DROP VIEW IF EXISTS v_stream_health;
CREATE VIEW v_stream_health AS
SELECT
    REPLACE(r.name, 'stream_rows.', '')            AS sport,
    r.value                                        AS rows,
    COALESCE(cl.value, 0)                          AS closes,
    COALESCE(rf.value, 0)                          AS refused,
    COALESCE(rs.value, 0)                          AS resyncs,
    COALESCE(pr.value, 0)                          AS player_rows,
    COALESCE(ob.value, 0)                          AS onboard,
    ROUND(COALESCE(up.value, 0), 1)                AS useful_pct,
    datetime(r.ts, 'unixepoch', 'localtime')       AS measured,
    ROUND((strftime('%s', 'now') - r.ts) / 60.0, 1) AS age_m,
    -- The board FILE's own age, not this sport's. One number repeated on
    -- every row on purpose: a 0% run across every sport at once means the
    -- board underneath all of them is stale, which no per-sport column can
    -- say by itself. See run.stream.Collector._board_age_h.
    ROUND((SELECT value FROM metrics WHERE name = 'stream_board_age_h'
           ORDER BY ts DESC LIMIT 1), 2)           AS board_age_h
FROM metrics r
LEFT JOIN metrics cl ON cl.name = 'stream_closes.'      || REPLACE(r.name, 'stream_rows.', '') AND cl.ts = r.ts
LEFT JOIN metrics rf ON rf.name = 'stream_refused.'     || REPLACE(r.name, 'stream_rows.', '') AND rf.ts = r.ts
LEFT JOIN metrics rs ON rs.name = 'stream_resyncs.'     || REPLACE(r.name, 'stream_rows.', '') AND rs.ts = r.ts
LEFT JOIN metrics pr ON pr.name = 'stream_player_rows.' || REPLACE(r.name, 'stream_rows.', '') AND pr.ts = r.ts
LEFT JOIN metrics ob ON ob.name = 'stream_onboard.'     || REPLACE(r.name, 'stream_rows.', '') AND ob.ts = r.ts
LEFT JOIN metrics up ON up.name = 'stream_useful_pct.'  || REPLACE(r.name, 'stream_rows.', '') AND up.ts = r.ts
WHERE r.name LIKE 'stream_rows.%'
  AND r.ts = (SELECT MAX(ts) FROM metrics WHERE name = r.name)
ORDER BY r.value DESC;

__MARKET_STAT_SEED__

-- The board against real book prices, LIVE -- not PrizePicks' own re-quote
-- (that comparison, against a DFS flat-payout feed with no odds to devig, is
-- run.query --events' v_board_vs_stream). RETURNS NO BOOK COLUMNS TODAY:
-- `quotes` had two writers, run.stream (shared.quotestore, real books only)
-- and pickem_ui.py's live-pricing sessions, and both retired within a day of
-- each other -- run.stream 2026-09-14, pickem_ui 2026-09-16. The table was
-- emptied 2026-09-19 (docs/SCHEMA.md records where the pre-purge copy went),
-- so the LEFT JOIN below still yields a row per board line with every `q.`
-- column NULL. `v_edge`, off the event archive BoardLive.Archive writes, is
-- what this was reaching for; run/line_history.py explains why that is a
-- module rather than a view.
--
-- Only board.stat needs translating (stat_map, seeded above from
-- batch_pickem.league_markets.LEAGUES): shared.quotestore rows already carry
-- the canonical market name, normalised once at CAPTURE time in
-- run.stream.Collector._note_book_quote so this join never has to re-derive
-- it. player_key on both sides is shared.names.name_key(), already resolved
-- into both tables -- no fuzzy matching happens here.
--
-- One row per (board line x book): a market can have several books quoting
-- it, and collapsing them here would hide exactly the dispersion
-- shared/quotestore.py's own docstring says is the reason to keep raw quotes
-- instead of a pre-averaged number. Take AVG/MEDIAN(book_line) at read time.
DROP VIEW IF EXISTS v_board_vs_books;
CREATE VIEW v_board_vs_books AS
SELECT b.player, b.league, b.stat, b.line AS board_line, b.tier,
       b.source AS board_source, sm.canonical AS market,
       q.book, q.line AS book_line, q.over_american, q.under_american,
       q.sport, q.commence_time,
       ROUND((strftime('%s', 'now') - q.ingest_ts) / 60.0, 1) AS book_age_min
FROM board b
JOIN stat_map sm ON sm.league = b.league AND sm.pp_stat = lower(trim(b.stat))
LEFT JOIN quotes q ON q.player_key = b.player_key AND q.market = sm.canonical
WHERE b.player_key IS NOT NULL;

-- EVERY LINE, THE PRICE IT WAS JUDGED AT, AND WHAT HAPPENED. Start here for
-- "how do lines move toward game time, and should I trust the gap".
--
-- This is what v_board_vs_books above was reaching for and could not be: that
-- view joins `board` (current state, pruned every 36h) to `quotes` (whose
-- writer retired 2026-09-14, leaving it empty), so it describes a moment,
-- from a dead feed. This reads `line_moves`, which is append-only history
-- written by the Elixir matcher at the instant each quote was true.
--
-- LEFT JOIN, not INNER: an ungraded row still carries the movement, which is
-- most of the value and all of today's. An INNER join would empty this view
-- every evening and refill it the next morning, which reads as data loss.
-- A NULL `result` is a real answer -- not graded yet, or not MLB.
DROP VIEW IF EXISTS v_edge;
CREATE VIEW v_edge AS
SELECT m.move_id,
       m.projection_id AS id,
       -- THE SERIES KEY, exposed so every window function here and every
       -- query outside partitions on the same thing. projection_id alone is
       -- not safe: it is NULL before 2026-09-19, and SQLite treats NULLs as
       -- EQUAL in PARTITION BY, so those rows collapse into one giant
       -- partition per book -- silently merging different players.
       COALESCE(m.projection_id,
                m.player || '|' || COALESCE(m.market, '')
                         || '|' || COALESCE(m.start_time, '')) AS series_id,
       m.player, m.league, m.stat_key AS stats,
       m.board_line, m.pp_line, m.tier, m.board_source,
       m.market, m.book, m.book_line,
       m.over_american, m.under_american, m.sport,
       ROUND(m.secs_to_game / 3600.0, 3) AS time_to_game_hrs,
       m.fair_prob, m.edge, m.pp_side,
       g.over_hit AS result,
       g.value    AS actual_value,
       g.is_push,
       m.start_time,
       m.player_id,
       datetime(m.first_seen, 'unixepoch') AS observed_at,
       -- HOW LONG THIS STATE HELD. A state ends where the next one for the
       -- same series begins; NULL means it is still the current state (or the
       -- last we ever saw). This is why the table needs no UPDATE on every
       -- observation -- see shared/movestore.py.
       --
       -- COALESCE, NOT projection_id ALONE. SQLite treats NULLs as EQUAL for
       -- PARTITION BY, so every pre-2026-09-19 row (no projection_id) fell
       -- into ONE partition per book and LEAD() reached across unrelated
       -- players -- reporting an 8-hour hold as 0.0 minutes. The fallback is
       -- the same series key run/backfill_moves.py deduplicates on, so the
       -- view and the writer agree on what a series is.
       ROUND((LEAD(m.first_seen) OVER (
                  PARTITION BY COALESCE(m.projection_id,
                                        m.player || '|' || COALESCE(m.market, '')
                                                 || '|' || COALESCE(m.start_time, '')),
                               m.book
                  ORDER BY m.first_seen) - m.first_seen) / 60.0, 1)
           AS held_minutes
FROM line_moves m
LEFT JOIN graded_legs g ON g.projection_id = m.projection_id;

-- ONE ROW PER BET, for "how did these do". v_edge is one row per CHANGE, so
-- averaging over it weights a projection by how often its line moved -- a
-- line that churned all day counts more than one that never budged.
--
-- The last state BEFORE the game, not the last state overall: ordering by
-- time alone picks an in-game quote, which prices a different thing than the
-- bet that was actually available.
DROP VIEW IF EXISTS v_edge_latest;
CREATE VIEW v_edge_latest AS
SELECT * FROM (
    SELECT v.*,
           ROW_NUMBER() OVER (
               PARTITION BY v.series_id, v.book
               ORDER BY CASE WHEN v.time_to_game_hrs >= 0
                             THEN v.time_to_game_hrs ELSE 1e9 END ASC
           ) AS rn
    FROM v_edge v
) WHERE rn = 1;

-- Every PrizePicks line MOVE, with the ones that undo each other flagged.
-- Measured 2026-10-15 over the first 17h of pp_line_history: 1,483 standard
-- moves, and 450 of 646 consecutive move pairs on one projection went straight
-- back to the line before -- Jayden Daniels' pass completions alternated
-- 19.5 / 19.0 thirteen times in six hours, 20-40 minutes apart, every row with
-- a fresh feed `last_update` (so not a stale batch, which the poller already
-- drops). Whatever the cause, an A -> B -> A pair is not two pieces of evidence
-- about where PrizePicks is going. `flip` = 1 on a move that returns to the
-- line before the previous move, or that the next move returns from; a
-- question about line movement should read `flip = 0`.
DROP VIEW IF EXISTS v_pp_line_moves;
CREATE VIEW v_pp_line_moves AS
SELECT hist_id, projection_id, source, league, player, stat_key, tier,
       prev_line, line, line - prev_line AS step, start_time, observed_ts,
       (CAST(strftime('%s', start_time) AS REAL) - observed_ts) / 3600.0
           AS hours_to_start,
       book_line, book_p_over,
       CASE WHEN abs(line - _before) < 1e-6 OR abs(_next - prev_line) < 1e-6
            THEN 1 ELSE 0 END AS flip
FROM (
    SELECT h.*,
           LAG(h.prev_line) OVER w AS _before,
           LEAD(h.line) OVER w AS _next
    FROM pp_line_history h
    WHERE h.event = 'move'
    WINDOW w AS (PARTITION BY h.projection_id ORDER BY h.observed_ts, h.hist_id)
);
"""

def _sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _market_stat_seed_sql() -> str:
    """DDL + data for market_map/stat_map, built from the SAME dicts
    run.query's DuckDB attach seeds itself from (market_map_pairs,
    stat_map_rows) -- one definition of each table, read by both engines.

    DELETE-then-INSERT rather than INSERT OR IGNORE: this whole string is
    rebuilt fresh at every process start (see db.register's per-process
    _applied tracking), so a code change to either mapping should replace
    what is here, not accumulate beside it.
    """
    from batch_pickem.league_markets import stat_map_rows
    from shared.feeds.parlayapi import market_map_pairs

    out = ["CREATE TABLE IF NOT EXISTS market_map(raw_key TEXT, canonical TEXT);",
           "DELETE FROM market_map;",
           "CREATE TABLE IF NOT EXISTS stat_map(league TEXT, pp_stat TEXT, canonical TEXT);",
           "DELETE FROM stat_map;"]
    pairs = market_map_pairs()
    if pairs:
        vals = ", ".join(f"({_sql_str(a)}, {_sql_str(b)})" for a, b in pairs)
        out.append(f"INSERT INTO market_map VALUES {vals};")
    rows = stat_map_rows()
    if rows:
        vals = ", ".join(f"({_sql_str(a)}, {_sql_str(b)}, {_sql_str(c)})"
                         for a, b, c in rows)
        out.append(f"INSERT INTO stat_map VALUES {vals};")
    return "\n".join(out)


_VIEWS = _VIEWS.replace("__MARKET_STAT_SEED__", _market_stat_seed_sql())

# The job classification is a Python dict (runlog.JOB_KIND) and the views need
# it as SQL. Substituting here keeps ONE source: a job cannot read "batch" in
# Grafana and "stream" on the page, because both are generated from the same
# mapping. See runlog.kind_case_sql.
_VIEWS = _VIEWS.replace("__KIND_CASE__", runlog.kind_case_sql("job"))

# And the same argument for the orphan threshold: a 'running' row younger than
# runlog.ORPHAN_MIN_AGE_S is a job that is still working, and v_job_health must
# agree with runlog.orphans() about where that line is.
_VIEWS = _VIEWS.replace("__ORPHAN__", runlog.orphan_clause_sql("started_ts"))

# Same argument for the outcome-source ranking: outcomestore.SOURCE_RANK
# decides which feed `value_for()` believes, and the view has to believe the
# same one or Datasette and Python disagree about what happened in a game.
_VIEWS = _VIEWS.replace("__BEST_SOURCE__", outcomestore.best_source_clause(
    "o", "c.game_id", "c.player_id", "c.stat_key"))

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
    "v_job_health": "per job over 14d: runs, failures, orphans "
                     "(running > 3h, not running now), timing",
    "v_tier_sides": "hit rate by tier AND takeable side -- demons are two populations",
    "v_stat_edge": "is any stat NOT a coin flip? z counts GAMES, not legs",
    "v_calibration": "book probability vs what happened -- READ THE games COLUMN",
    "v_edge_test": "does disagreeing with the line pay? read `excess`, not hit rate",
    "v_stream_health": "per SPORT socket, not the collector as one thing: rows, "
                       "closes, refused, resyncs, useful%",
    "v_board_vs_books": "board lines beside REAL book quotes, live -- one row "
                        "per (board line x book); NULL book = no live coverage yet",
    "v_pp_line_moves": "PrizePicks line moves; flip=1 marks an A->B->A pair "
                       "(most of them) -- analyse flip=0",
}
