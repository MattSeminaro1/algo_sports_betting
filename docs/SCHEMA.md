# The database: what is in it, how it joins, what to query

Everything lives in one SQLite file, `data/board.db`. This is a map of it, aimed
at someone opening it in DBeaver who wants to ask real questions without first
reading the code that wrote it.

`docs/PIPELINE.md` explains the ORDER jobs run in and why. This explains the
SHAPE they leave behind.

---

## Connecting with DBeaver

**New Connection → SQLite → Path:** `C:\Users\matts\algo_sports_betting\data\board.db`

**Read only. This is a live database.** The Elixir relay writes to it
continuously while you browse — the `-wal` file is routinely tens of megabytes.
SQLite allows many readers alongside one writer, so querying is safe, but a
DBeaver editor left sitting on an uncommitted change holds the write lock and
stalls every writer in the system. That is not hypothetical: a held write lock
once blocked every write for 45 minutes while every dashboard stayed green,
because reads were unaffected (see `run/doctor.py`'s `check_orphans`).

So: SELECT freely, never UPDATE/INSERT/DELETE, and do not leave a data-grid
edit open. If you want to be certain, tick **Connection → Edit → General →
Read-only connection**, which makes DBeaver refuse writes for you.

**The tick history is NOT in here.** `data/events/date=*/venue=*/*.jsonl(.gz)`
holds hundreds of megabytes of raw quote and match history, which SQLite cannot
read — so DBeaver cannot see it and neither can any view in this file.

Query it with **`python -m run.query --events "<sql>"`**, which reads the
partitions in place through DuckDB. Two views, because there are two archives
written by two different producers:

| View | Written by | One row is |
|---|---|---|
| `matched` | `phx/board_live` (Elixir) | a PrizePicks line matched to a book quote — **this is the live one** |
| `events` | `run/ingest` | a raw feed tick, wrapped in a `payload` struct |

They are deliberately separate rather than unioned: their columns have almost
nothing in common, so `SELECT *` over a union would be mostly NULL either way.
`events` has had no new rows since `run/stream.py` retired on 2026-09-15.

Two DuckDB quirks worth knowing before your first query: **`at` is a reserved
word**, so write `"at"`; and it is already typed as a `TIMESTAMP`, so use
`date_trunc('hour', "at")` rather than string slicing.

---

## The shape of it

Three layers. Almost every question is answered by one of them.

```
  IDENTITY            what things ARE, resolved once and reused
    teams  players  games
    team_alias  player_alias  game_alias
         |
         |  every fact below carries these ids, never a raw name
         v
  FACTS               what was OFFERED, and what HAPPENED
    board          every PrizePicks line seen (the menu)
    quotes         every sportsbook price seen (EMPTY -- see below)
    closing_lines  the book consensus, frozen before first pitch
    outcomes       what the player actually did (the VALUE, never a verdict)
    graded_legs    a board line joined to its outcome (the scoreboard)
         |
         v
  OPERATIONS          whether the machine is working
    runs  metrics  watchdog_alerts  entries  transactions  account_snapshots
```

### The two rules everything depends on

**1. Store the value, not the verdict.** `outcomes.value` is "Judge had 2 hits",
never "the over hit". A verdict is only true relative to a line, and lines
change; the value stays true forever. `graded_legs` is where a value meets a
line and becomes a verdict — and it can be rebuilt from scratch, because the
raw ingredient was kept.

**2. Resolve identity once, on write.** A name is not an id. "A. Judge",
"Aaron Judge" and PrizePicks' own key all resolve to `mlb:aaron_judge` at the
moment a row is written, so every later join is an exact match on an id rather
than a fuzzy string comparison that might silently disagree with itself. When
the resolver cannot be sure, it REFUSES and records the ambiguity in
`identity_conflicts` rather than guessing — see below.

---

## Identity tables

| Table | Rows | What it is |
|---|---|---|
| `teams` | ~1,500 | One row per team per league. `team_id` like `mlb:los_angeles_dodgers` |
| `players` | ~12,900 | One row per player per league. `player_id` like `mlb:aaron_judge`; a second real person with the same name gets `#2` |
| `games` | ~190 | One row per game. **MLB only** — see the warning below |
| `team_alias` | ~1,700 | (source, league, source_key) → `team_id`. How "LAD" and "Dodgers" reach the same team |
| `player_alias` | ~14,600 | (source, league, source_key) → `player_id`. The crosswalk between PrizePicks, ParlayAPI and MLB's own ids |
| `game_alias` | ~200 | Same idea for games |
| `identity_conflicts` | 0 | Names the resolver refused to guess at. **Should be empty** |

**`identity_conflicts` is a to-do list, not an error log.** A row means two real
things share a name and the system declined to pick — for example two Max
Muncys, one on the Dodgers and one on the Athletics. Rows referencing an
unresolved name never get graded, so they quietly vanish from every hit-rate
number until a human binds them.

### ⚠ `games` is MLB only

`run/sync_games.py` builds this from MLB's Stats API, and that is the only
schedule client in the repo. There is no NFL or CFB equivalent.

The reason only a schedule may create a game is worth knowing: a PrizePicks row
names the player's team and the opponent but **never says who is home**. "TB vs
NYM" reads identically either way, so a game created from the board has 50/50
orientation and the wrong half become duplicate ids the moment the real
schedule disagrees. Two ids for one game is exactly what the identity layer
exists to prevent, and it would be invisible — both ids look reasonable.

**What this costs you:** anything that resolves player → team → game only works
for MLB. `run/snapshot_lines.py` stores nothing for football for this reason.
It is also why the Elixir matcher writes `secs_to_game` straight into the event
archive: time-to-game analysis across all sports cannot depend on this table.

---

## Fact tables

### `board` — the menu (~71,000 rows)

Every PrizePicks line seen. **This is an archive, not a current snapshot:**
rows are kept for 36 hours, so last night's games sit beside tonight's.

Key columns:

- `projection_id` — PrizePicks' own id, the primary key
- `line`, `tier` (`standard` / `demon` / `goblin`), `stat`
- `flash_line` — **when set, THIS is the number you would bet.** A flash sale
  replaces the line rather than annotating it; a real row carried `line=57.5`
  with `flash_line=34.5`
- `status` — `pre_game`, `in_progress`, `finished`, `suspended`, `removed`.
  **Filter on this.** 44% of rows were unbettable when last measured
- `source` — `scrape` (the 17:00 batch, whole board) or `live` (the browser
  extension and websocket deltas, whatever was being watched)
- `updated` — unix seconds, when this row was last refreshed

Use **`v_board_open`** rather than `board` unless you specifically want history.

### `quotes` — sportsbook prices (**empty**)

Two-sided American odds per book, per line, over time. Joined to the board by
`player_key` + `market`, not by id — the one place a normalized name was the key.

**Emptied 2026-09-19.** Its writer, `run/stream.py`, retired on 2026-09-15, so
the newest row was four days stale and every game in it had already started.
The table is kept (code still references it) but holds nothing. The live
equivalent is the event archive — see `v_edge` below, which carries the same
American prices per observation with a countdown attached.

Last state before the purge is in `data/backups/pre_purge_2026-09-19.db`.

### `closing_lines` — the consensus, frozen (~2,300 rows)

The book consensus captured **before first pitch**, once per day. `linestore`
refuses a quote taken after the game starts, so this is permanently clean. The
row carries both `book_line` and `pp_line` plus `line_match`, because the two
frequently differ and a probability computed at one line does not describe the
other.

**This is the dataset for "are the books calibrated".** It cannot be
reconstructed later — once a game starts, the pre-game consensus is gone.

### `outcomes` — what happened (~57,000 rows)

`(game_id, player_id, stat_key) → value`. One row per player per stat per game.
The value only; no line, no verdict.

### `graded_legs` — the scoreboard (~4,700 rows)

A board line joined to its outcome. `over_hit` (0/1), `is_push`, plus the line,
tier and value that produced it. **This is the table every hit rate comes
from.** It is derived, so it can be rebuilt from `board` + `outcomes`.

`is_push` matters: a pushed leg produced no decision — it voids and re-prices
the entry a size down — so it must be excluded from BOTH sides of any rate, not
just the numerator. Every view here already does that.

---

## Operations tables

| Table | What it answers |
|---|---|
| `runs` | Every job execution: start, end, status, error. "Did settlement run?" |
| `metrics` | Hourly time series — archive growth, board coverage, stream freshness. Feeds Grafana |
| `watchdog_alerts` | Alert dedup state: what has been pushed, when, how often |
| `entries` | Your placed PrizePicks entries |
| `transactions` | Deposits and withdrawals — the Performance tab's source |
| `account_snapshots` | Balance over time |
| `entry_legs` | **Emptied 2026-09-19** — held 10 rows, stale since 2026-09-10, written by nothing. `shared/payoutaudit.py` reads it and now sees no legs; it audits from `entries` instead |

---

## The views — start here

Fourteen views already encode the correct joins, the push exclusions and the
tier splits. Prefer them to raw tables; each one exists because a naive query
over the same data gave a subtly wrong answer.

### Analysis

| View | Question it answers |
|---|---|
| **`v_tier_sides`** | Hit rate by tier and side. **The core edge question.** Splits by `wager_sides` because a forced-over demon is a different bet from a two-way standard |
| **`v_calibration`** | Predicted vs observed, by probability band. Are the books right? `gap` is the miss |
| `v_stat_edge` | The same, per stat — where the edge actually lives |
| `v_edge_test` | Does a bigger edge produce a better hit rate? Buckets by distance from 0.50 |
| `v_graded_legs` | Readable `graded_legs`: names instead of ids |
| `v_closing_lines` | Readable `closing_lines`, joined to the outcome |
| `v_board_vs_books` | ⚠ **Returns nothing.** Its `quotes` side was emptied 2026-09-19 (see above). Use `v_edge` in `analysis.duckdb`, or `python -m run.line_history` |

### Coverage and health

| View | Question it answers |
|---|---|
| `v_coverage_by_date` | How much got graded each slate. **The rate here is standard-only on purpose** — a pooled rate across tiers describes no bet anyone can place |
| `v_board_open` | The board, filtered to games that have not started |
| `v_games`, `v_players` | Readable dimensions with names joined in |
| `v_job_health` | Per-job: last run, failures, how late |
| `v_runs` | Individual job executions |
| `v_stream_health` | Per-sport live feed freshness |

---

## Queries to start with

**What is my measured hit rate, by tier and side?**

```sql
SELECT * FROM v_tier_sides ORDER BY legs DESC;
```

**Are the books calibrated?** `gap` near 0 means the devigged probability is
honest. Ignore bands with few legs.

```sql
SELECT * FROM v_calibration
WHERE legs >= 50
ORDER BY pp_tier, band;
```

**Which stats carry a real edge?**

```sql
-- `z` is how many standard deviations the over rate sits from a coinflip,
-- which is the column to sort by: a 0.62 rate over 40 legs is noise, the same
-- rate over 900 is a finding.
SELECT * FROM v_stat_edge
WHERE legs >= 100
ORDER BY ABS(z) DESC;
```

**What can I bet right now, standard tier only?**

```sql
SELECT player, team, stat, line, tier, start_time
FROM v_board_open
WHERE tier = 'standard' AND league = 'MLB'
ORDER BY start_time
LIMIT 50;
```

**Flash sales currently on the board** — the largest discounts PrizePicks
offers, and the reason `flash_line` matters:

```sql
SELECT player, stat, line AS was, flash_line AS now,
       ROUND(100.0 * (line - flash_line) / line, 1) AS pct_softer,
       league, start_time
FROM board
WHERE flash_line IS NOT NULL
  AND status = 'pre_game'
ORDER BY pct_softer DESC;
```

**How did one player's line move before the game — in SQL?** Not SQLite: the
movement lives in the event archive. Through DuckDB, showing only the moments
something actually changed (the same quote re-arrives every few seconds):

```bash
python -m run.query --events "
WITH s AS (
  SELECT pp_start_time, secs_to_game, pp_line, book_line, pp_side, book,
         LAG(pp_line)   OVER w AS prev_pp,
         LAG(book_line) OVER w AS prev_book
  FROM matched
  WHERE player = 'Cam Edwards' AND market = 'Rush Yards'
    AND pp_start_time IS NOT NULL          -- see the warning below
  WINDOW w AS (PARTITION BY pp_start_time, book ORDER BY secs_to_game DESC)
)
SELECT pp_start_time,
       ROUND(secs_to_game/3600.0, 2) AS hrs_to_game,
       pp_line, book_line, ROUND(pp_line - book_line, 2) AS gap, pp_side, book
FROM s
WHERE prev_pp IS NULL OR pp_line <> prev_pp OR book_line <> prev_book
ORDER BY pp_start_time DESC, secs_to_game DESC"
```

`PARTITION BY pp_start_time, book` is the whole safety of this query.
Without `pp_start_time` it compares tonight's line to last week's game;
without `book`, to a different bookmaker's opinion at the same instant.

⚠ **`pp_start_time` and `secs_to_game` only exist from 2026-09-18.** Older
rows have both NULL, so they cannot be placed in a game or on a countdown —
and left unfiltered they pool in. The query above drops them explicitly; a
real example of what that prevents is Cam Edwards' 90.5 Rush Yards line from
2026-09-12 sorting in beside tonight's 49.5.

**When did the stream stop?** Every silent stretch in the archive, longest
first:

```bash
python -m run.query --events "
WITH h AS (SELECT date_trunc('hour', \"at\") AS hr FROM matched GROUP BY 1),
     g AS (SELECT hr, LAG(hr) OVER (ORDER BY hr) AS prev FROM h)
SELECT prev AS last_seen, hr AS resumed, datediff('hour', prev, hr) - 1 AS hours_silent
FROM g WHERE datediff('hour', prev, hr) > 1
ORDER BY hours_silent DESC"
```

This counts hours in which *nothing at all* was matched across every sport,
which is the honest definition of an outage here — a single sport going quiet
overnight is normal, all of them going quiet is not.

**Or without SQL**, per player, which also splits games for you:

```bash
python -m run.line_history --list                        # what is chartable
python -m run.line_history --player "Mark Andrews"       # one player
python -m run.line_history --player "Mark Andrews" --book sleeper
python -m run.line_history --player "Mark Andrews" --csv > andrews.csv
```

Each row is one observation carrying `hrs_to_game`, `pp_line`, `book_line`,
their gap, the devigged probability and which book quoted it. Pass `--book` to
isolate one: several books quote the same player and disagree at any instant,
so a pooled series mixes "the market moved" with "a different book answered".

---

## `v_edge` — every line, its price, and what happened, in one table

The columns needed to judge a bet live in two stores that cannot see each
other: the movement, countdown and book price are JSONL in `data/events`
(SQLite cannot read it), the result is in `board.db` (DuckDB will not find it
alone). `run/build_analysis_db.py` writes that join down once:

```bash
python -m run.build_analysis_db        # rebuild (~1 min for 3 days)
python -m run.build_analysis_db --days 30
```

It produces **`data/analysis.duckdb`**. Two ways in:

**DBeaver** — *Database → New Database Connection → DuckDB → Path* =
`C:\Users\matts\algo_sports_betting\data\analysis.duckdb`, then **Finish**
(DBeaver downloads the driver on first use). Tick *Connection settings →
General → Read-only* if you want the GUI to refuse writes for you.

The file is written in DuckDB's `v0.10.2` storage format, so any recent driver
reads it. **DuckDB takes an exclusive lock**: disconnect in DBeaver
(right-click → Disconnect) before rebuilding, or the build fails.

**Command line** — no driver, no GUI:

```bash
python -m run.query --analysis                      # columns, row counts, examples
python -m run.query --analysis "SELECT * FROM v_edge_latest LIMIT 20"
python -m run.query --analysis "<sql>" --csv > out.csv
```

Opened read-only either way, and `board.db` itself is never touched — its rows
were baked in at build time.

| Column | Meaning |
|---|---|
| `id` | `projection_id` — PrizePicks' key, one per player per stat **per game** |
| `player`, `league`, `stats`, `market`, `sport` | who and what |
| `board_line` | the raw PrizePicks line |
| `pp_line` | **the line you would actually bet** — flash sale applied |
| `tier`, `board_source` | `standard`/`demon`/`goblin`; `scrape` or `live` |
| `book`, `book_line` | which book, and its number |
| `over_american`, `under_american` | the prices `fair_prob` was devigged from |
| `time_to_game_hrs` | hours to first pitch, negative once underway |
| `fair_prob` | devigged P(over), **at the book's line** |
| `edge` | `line_edge` — how far PrizePicks sits from the book |
| `pp_side` | the side this app would take, accounting for the gap |
| `result` | 1 = over hit, 0 = under, **NULL = not graded yet** |
| `actual_value`, `is_push` | what the player did; whether it voided |

### ⚠ This file is a SNAPSHOT. `board.db` is live; this is not.

The distinction matters most when it is least visible — a stale table looks
exactly like a fresh one.

| Object | Kind | Freshness |
|---|---|---|
| `v_edge`, `v_edge_latest` | **tables** | **frozen at build time.** Re-run the builder to refresh |
| `matched` | **view** over the JSONL glob | **live** — re-reads the archive on every query |

Measured right after a build, in one connection:

```
v_edge  (TABLE) newest = 19:37:24      <- frozen
matched (VIEW)  newest = 19:38:54      <- 90s ahead, and moved again on the next query
```

So `matched` answers "what is happening right now" without a rebuild, at the
cost of re-parsing JSONL each time (~9M rows). `v_edge` answers everything
else, fast, as of the last build. The builder prints its own newest
observation so you can always tell how stale it is.

There is no scheduled refresh — run the builder when you want current data.
`--days N` limits what gets **materialized** into `v_edge`; it never narrows
`matched`, which always globs the whole archive.

**Two views, and picking the wrong one is the easy mistake:**

- **`v_edge`** — one row per *observation*. The same projection re-arrives
  every few seconds, and that is what makes movement visible. Counting rows
  counts observations, not bets.
- **`v_edge_latest`** — one row per projection per book, the **last look
  before the game**. This is the one for "how did these bets do". Averaging
  over `v_edge` instead weights a projection by how often it was quoted, so a
  line watched for nine hours outvotes one seen once.

```sql
-- Does the app's side actually win, by how soft PrizePicks was?
SELECT CASE WHEN edge = 0 THEN 'exact'
            WHEN edge < 0.05 THEN '0-5%'
            WHEN edge < 0.15 THEN '5-15%' ELSE '15%+' END AS gap_band,
       COUNT(*) AS bets,
       ROUND(AVG(CASE WHEN pp_side = 'Over' THEN result ELSE 1 - result END), 4) AS hit
FROM v_edge_latest
WHERE result IS NOT NULL AND is_push = 0
GROUP BY 1 ORDER BY 1;
```

⚠ **`result` is NULL for most rows today**, and that is honest rather than
broken: grading runs through the MLB-only `games` table, a leg grades the
morning after its game, and only rows archived from 2026-09-19 carry
`projection_id` to join on at all. `over_american`, `under_american` and
`board_source` are NULL for anything archived before the deploy that added
them — the build prints exactly which columns are in that state.

**Rebuild, don't append.** The file is derived; delete it and re-run. Close
DBeaver's connection first — DuckDB takes an exclusive lock.

---

## When are the lines most accurate, and how much is a gap worth?

Three questions that are really one: **how do the book and PrizePicks lines move
as the game approaches, what actually happened, and therefore when should a bet
go in?**

No SQL answers this, and the reason is worth understanding. The movement lives
in the event archive (one JSONL row per match, each stamped with
`secs_to_game` — the countdown at the instant that quote was true). The result
lives in `graded_legs`, in SQLite. Those are two different stores, and until
2026-09-19 there was **no key joining them**: the archive carried player names
and market strings but not a single id, so connecting movement to outcome meant
a fuzzy string match — exactly what the identity layer exists to prevent.

Every archived row now carries `projection_id`, `player_id` and `stat_key`.
`projection_id` is PrizePicks' own key and is present on 100% of `graded_legs`,
so the join is exact and one-hop:

```bash
python -m run.timing_edge                # accuracy by time to game
python -m run.timing_edge --gaps         # does a bigger gap actually pay?
python -m run.timing_edge --days 14 --csv
```

Each row is one time-to-game bucket (`24h+` down to `in-game`):

| Column | What it tells you |
|---|---|
| `gap` | Mean \|PrizePicks − book\| at that distance. **How far apart the two markets are** |
| `moved%` | How often the PrizePicks line changed from the previous observation — line movement, as distinct from the gap |
| `legs` | Graded legs behind the result columns. **Read this first** |
| `pred` / `actual` | The book's devigged P(over) vs what happened |
| `calib` | `actual − pred`. Near zero means the book was honest at that distance; consistently non-zero is where an edge lives |
| `pp side` | How often the side this app recommends actually hit — the number you bet on |

**Two caveats that decide how to read it today:**

1. **Only rows archived from 2026-09-19 onward carry keys.** Older rows still
   show movement (`gap`, `moved%`) but can never reach a result, so the result
   columns stay empty while the backlog fills. The footer prints the exact
   counts rather than hiding the shortfall.
2. **`graded_legs` is MLB-only**, because grading runs through `games`, and
   `games` is MLB-only (see above). Football movement is recorded but not yet
   scored, and a leg grades the morning after its game.

**The movement columns already work.** The first read showed the gap widest the
night before (~1.4 at `24h+`), tightening through the middle of the day
(~0.6–0.7 in the 3–24h window), then **widening again inside the last hour**
(~0.9) before collapsing in-game. A gap that reopens near kickoff is PrizePicks
declining to follow a late market move — which is the shape a real edge has.
Treat it as a hypothesis until the `pp side` column has legs behind it.

For one player rather than the whole board, use `python -m run.line_history`
(below).

### One player's stat in two different games never merges

A player's Points tonight and the same player's Points tomorrow are two
different bets sharing a name and a stat. **3,069 player/stat pairs in `board`
span more than one game date right now**, so this is the ordinary case, not a
corner.

What keeps them apart, in order of strength:

| Key | Scope | Where |
|---|---|---|
| `projection_id` | **one player, one stat, one game, one offering** | `board`, `graded_legs`, and archived rows from 2026-09-19 |
| `game_id` | one game | `graded_legs`, `outcomes`, `games` (MLB only) |
| `pp_start_time` | one game | every archived row, 100% |

`projection_id` is PrizePicks' own key and they issue a **new one per game** —
verified unique across all 4,734 rows of `graded_legs`. So any join on it is
already game-scoped and cannot mix slates. `outcomes` is keyed
`(game_id, player_id, stat_key)` for the same reason: `player_id + stat_key`
alone would collapse a season into one row.

**The rule for your own queries: never join or group on `player`/`player_id` +
`stat` alone.** That is the shape that silently averages two games together.

```sql
-- WRONG: pools every game this player has played
SELECT player, stat, COUNT(*) legs, AVG(over_hit)
FROM v_graded_legs
WHERE player = 'Daulton Varsho' AND stat = 'Hits+Runs+RBIs'
GROUP BY player, stat;
--  -> legs 16, AVG(over_hit) 0.0625

-- RIGHT: one row per game, and the line and tier that made it a bet
SELECT player, stat, game_date, line, tier, value, over_hit
FROM v_graded_legs
WHERE player = 'Daulton Varsho' AND stat = 'Hits+Runs+RBIs'
ORDER BY game_date DESC;
--  -> 4 games. value is 0,0,1,0 -- ONE outcome per game, as it should be.
--     The 16 "legs" were 16 LINES across those 4 games (3.5 and 1.5 on the
--     same night, demon and goblin side by side), not 16 events.
```

The pooled 6.25% is not a hit rate for anything anyone could bet: it blends
four games, several lines per game, and two tiers (see trap 5). Note also that
`value` repeats within a game — that is correct, one outcome per player per
stat per game, offered at several lines.

Grouping across games is fine when that is the actual question ("what is this
player's hit rate on Hits+Runs+RBIs over the season, standard tier") — the
trap is doing it by accident while asking about one bet.

`run/line_history.py` splits its series by `pp_start_time` for exactly this
reason, and keys on the full timestamp rather than the date because an MLB
doubleheader puts two real games on one date:

```bash
python -m run.line_history --player "Shay Whitcomb" --games   # list the games
python -m run.line_history --player "Shay Whitcomb" --game 2026-09-18
```

It shows one game at a time and names the others rather than charting a
pooled series, which previously read as a line moving 0.5 → 1.5 between two
games in which neither line moved.

**Is the machine healthy?**

```sql
SELECT job, runs, failures, orphans, last_run, age_h
FROM v_job_health
ORDER BY age_h DESC;
```

**Grading over time** — a flat line here means collection stopped:

```sql
SELECT * FROM v_coverage_by_date ORDER BY game_date DESC LIMIT 14;
```

---

## Traps worth knowing before you trust a number

1. **`board` includes finished games.** Filter `status = 'pre_game'`, or use
   `v_board_open`. 44% of rows were unbettable when last measured.
2. **`flash_line` overrides `line`.** Query `line` alone and you are reading a
   number nobody could bet.
3. **Pushes must leave both sides of a rate.** Use `is_push = 0`, or a view.
4. **`pp_line` and `book_line` frequently differ** in `closing_lines` — 45% of
   live matches sit at different numbers. A probability computed at the book's
   line does not describe the PrizePicks line. Filter `line_match = 1` when
   comparing like with like.
5. **Do not pool hit rates across tiers.** Standard sits near 0.50, demon near
   0.20, goblin near 0.65. A blend describes no real bet.
6. **`games` is MLB only** — any join through it silently drops every other
   sport rather than erroring.
7. **A player plays again tomorrow.** Grouping or joining on player + stat
   alone merges two different bets: 3,069 player/stat pairs in `board` span
   more than one game date right now. Add `game_date`/`game_id`, or join on
   `projection_id`, which is already scoped to one game. See
   [the section above](#one-players-stat-in-two-different-games-never-merges).
