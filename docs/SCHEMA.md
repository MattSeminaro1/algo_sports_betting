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
| `events` | `run/stream.py` (**retired 2026-09-15**) | a raw feed tick, wrapped in a `payload` struct |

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
    line_moves     every time a line or price CHANGED (-> v_edge)
    pp_line_history every PrizePicks line opened, moved, pulled, returned (poll_board)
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
| `games` | ~4,000 | One row per game, **every league** — 298 MLB, 1,873 tennis, 541 CFB, 81 NFL. See the warning below for which of them can be GRADED |
| `team_alias` | ~1,700 | (source, league, source_key) → `team_id`. How "LAD" and "Dodgers" reach the same team |
| `player_alias` | ~14,600 | (source, league, source_key) → `player_id`. The crosswalk between PrizePicks, ParlayAPI and MLB's own ids |
| `game_alias` | ~200 | Same idea for games |
| `identity_conflicts` | 0 | Names the resolver refused to guess at. **Should be empty** |

**`identity_conflicts` is a to-do list, not an error log.** A row means two real
things share a name and the system declined to pick — for example two Max
Muncys, one on the Dodgers and one on the Athletics. Rows referencing an
unresolved name never get graded, so they quietly vanish from every hit-rate
number until a human binds them.

### ⚠ `games` is NOT MLB only — it stopped being that on 2026-09-22

This section said "MLB only, there is no NFL or CFB equivalent" until
2026-10-04, and it was wrong for a fortnight. `run/sync_games.py` reads
**three** sources, not one: MLB's Stats API for MLB (and nothing else may
create an MLB game, because MLB `outcomes` resolve to its gamePks), ParlayAPI's
`/events` for upcoming fixtures in every other league, and ESPN for games
already played — ESPN states `homeAway` per competitor, which is what qualifies
it to create rather than merely link. See that module's own docstring, and
`tests/test_sync_games_all_leagues.py`.

**Not every ParlayAPI event is a game.** `basketball_nba` `/events` also lists
events on a four-minute grid of start times (19:03Z, 19:07Z, 19:11Z ...) that
slide hours later between calls, are absent from `/scores`, and never get a
box score, an ESPN event or a prop: 119 such NBA `games` rows from 10-01 to
10-15, alias `parlayapi` only. They are kept (nothing here deletes a
fixture), and `identity.game_for_team` ranks below any row another source
names or a board row links to. Off-grid minutes alone are not the signature:
real NFL kickoffs sit at 17:01Z and FCS games at :01.

The reason only a schedule may create a game is worth knowing: a PrizePicks row
names the player's team and the opponent but **never says who is home**. "TB vs
NYM" reads identically either way, so a game created from the board has 50/50
orientation and the wrong half become duplicate ids the moment the real
schedule disagrees. Two ids for one game is exactly what the identity layer
exists to prevent, and it would be invisible — both ids look reasonable.

**What it still costs you** is coverage, not capability: a league is here only
once something stated home and away for it, and ParlayAPI names CFB teams
inconsistently enough ("CCAR" on one event, a full name on the next) that some
board rows never find their game. That is the safe failure — `identity.link_game`
links or returns `None` and never creates — so the cost is a missing `game_id`,
never two ids for one game. `run/snapshot_lines.py` DOES now store football:
112 NFL rows over 3 games and 108 CFB rows over 7, against 7,097 MLB rows over
58 games, which is thin rather than absent.

It is also why the Elixir matcher writes `secs_to_game` straight into the event
archive: time-to-game analysis across all sports should not have to wait on a
fixture being linkable here.

---

## Fact tables

### `board` — the menu (~71,000 rows)

Every PrizePicks line seen. **This is an archive, not a current snapshot:**
rows are kept for 36 hours, so last night's games sit beside tonight's --
except a `parlayapi` row that is `removed`, linked to a game and not yet
graded, kept up to 7 days (`boardstore.UNGRADED_KEEP_S`), because nothing can
replay it if settlement misses a morning.

Key columns:

- `projection_id` — PrizePicks' own id, the primary key. Rows from
  `run.poll_board` carry a synthetic `pa:<hash>` instead (no PrizePicks id in
  ParlayAPI's feed): stable across line moves for standard lines, one per rung
  for demon/goblin
- `line`, `tier` (`standard` / `demon` / `goblin`), `stat`
- `flash_line` — **when set, THIS is the number you would bet.** A flash sale
  replaces the line rather than annotating it; a real row carried `line=57.5`
  with `flash_line=34.5`
- `status` — `pre_game`, `in_progress`, `finished`, `suspended`, `removed`.
  **Filter on this.** 44% of rows were unbettable when last measured
- `source` — `scrape` (the 17:00 batch, whole board), `live` (the browser
  extension and websocket deltas, whatever was being watched), or `parlayapi`
  (`run.poll_board` every 10 minutes since 2026-10-14 -- the main source while
  DataDome blocks the scrape; `wager_sides` is always NULL on these). A
  parlayapi row unseen for 2 hours is set to `status = 'removed'` rather
  than deleted, so it can still be graded; `materialize_graded` skips one when
  a scrape/live row holds the same line
- `updated` — unix seconds, when this row was last refreshed

Use **`v_board_open`** rather than `board` unless you specifically want history.

### `pp_line_history` — every PrizePicks line opened, moved, pulled, returned

Written by `run.poll_board` (`shared/pplinestore.py`), insert-only: `event` is
`open`, `move` (with `prev_line`), `pulled`, or `return` (a pulled line seen
again, `prev_line` the line it left at; logged as `open` before 2026-10-15
05:00); a state lasts until the next row
for the same `projection_id`. Because standard-line ids survive a move, one
`projection_id` is one line's whole life on the board. A pull is only logged
after 2 hours unseen -- ParlayAPI's feed rotates 15-25% of lines minute to
minute and refreshes parts of itself roughly hourly, so a missing poll is not
news. Started 2026-10-14 22:00, with a baseline `open` for every line live at
that moment.

**Pull and open rows before `pplinestore.RELIABLE_FROM_TS` (2026-10-15 02:00
CDT) are not trustworthy.** The window was 30 minutes then, which turned the
feed's hourly cycle into fake pull + re-open pairs: 5,849 of the first 9,557
pulls re-opened, and the wrongly removed lines kept re-opening for ~90
minutes after the fix. Filter `observed_ts >= RELIABLE_FROM_TS` for any pull
or open analysis; `move` rows from that period are fine.

**Most pulls are still the feed, after the fix.** 02:00-04:40 on 2026-10-15:
907 of 3,383 pulls came back, every one at the line it left with, after
200-250 minutes away (CFB; the window capped what could be seen). Drop a
`pulled` followed by a `return` at the same line before reading anything
into pulls.

**Half the moves are a line flipping back.** First 17h (to 2026-10-15
11:00): 1,483 standard moves, and 702 of them -- on 242 projections -- are
one half of an A -> B -> A pair; Jayden Daniels' pass completions alternated
19.5 / 19.0 thirteen times in six hours, 20-40 minutes apart. It is not a
stale batch replaying an old line: no row's feed `last_update` was more than
60s older than the last one seen for its line (the poller's straggler filter,
which drops those, has never fired). Not stale is not the same as fresh:
across the 17 hourly raw snapshots to 2026-10-15 11:25, PrizePicks rows'
`age_seconds` ran p50 138s, p90 284s, max 3,537s, and 76% were over a minute.
Ruled out, against those snapshots: a ladder rung mislabelled standard (the
alternate line matched a goblin/demon rung on only 63 of the 242); two
standard lines live at once under one key, which `fetch()` keys apart only
when both appear in the same poll (of the 281 projections flipping by 12:00,
11 ever showed two lines in one snapshot); and the row's `injury` note
changing with it (it splits the two lines cleanly on 3 of 106). No other
field differs between the A and B rows, so the cause is not identifiable
from the feed.
`v_pp_line_moves.flip` marks them; 781 moves remain, 92 with a book price.

**`book_line` / `book_p_over`** (since 2026-10-15 06:00): where the books
stood at the poll that wrote the row -- the consensus line, and P(over) AT
`line` (the devigged price on an exact line, the line-shift estimate
otherwise, NULL when guarded or unpriced). Stamped once by that poll from its
own match, so point-in-time; NULL on earlier rows and on props the matcher
did not price (about half, mostly CFB). This is the record for "does
PrizePicks follow the books": `line_moves` had a book quote near only 91 of
the first 653 standard moves.

```sql
-- did a standard move bring PrizePicks toward the books' 50/50 line?
SELECT h.league, COUNT(*) AS moves,
       AVG(ABS(h.book_p_over - 0.5)) AS after_gap,
       AVG((SELECT ABS(p.book_p_over - 0.5) FROM pp_line_history p
            WHERE p.projection_id = h.projection_id AND p.observed_ts < h.observed_ts
              AND p.book_p_over IS NOT NULL
            ORDER BY p.observed_ts DESC LIMIT 1)) AS before_gap
FROM v_pp_line_moves h
WHERE h.flip = 0 AND h.tier = 'standard' AND h.book_p_over IS NOT NULL
GROUP BY h.league;
```

```sql
-- the standard lines that moved most before their games
SELECT player, stat_key, COUNT(*) AS moves, MIN(prev_line), MAX(line)
FROM v_pp_line_moves WHERE flip = 0 AND tier = 'standard'
GROUP BY projection_id ORDER BY moves DESC LIMIT 20;
```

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

`shift_prob_over`, `shift_method` (`bracket` / `normal` / `negbin` / `poisson`; `negbin` since 2026-10-15),
`shift_sd` and `shift_guard` (added 2026-10-14) are the estimate *at
`pp_line`* for rows where `line_match = 0` — `batch_pickem/line_shift.py`.
NULL on every earlier row and on every exact-line row. `shift_guard` names why
not to trust it (`gap_too_large`, `single_book_large_gap`, `push_unpriced`,
`stale_quote`, `one_sided`); NULL means it passed. Graded by
`python -m batch_pickem.line_shift --calibration`.

**This is the dataset for "are the books calibrated".** It cannot be
reconstructed later — once a game starts, the pre-game consensus is gone.

### `outcomes` — what happened (~57,000 rows)

`(game_id, player_id, stat_key) → value`. One row per player per stat per game.
The value only; no line, no verdict.

### `graded_legs` — the scoreboard (~4,700 rows)

A board line joined to its outcome. `over_hit` (0/1), `is_push`, plus the line,
tier and value that produced it. **This is the table every hit rate comes
from.** It is derived, so it can be rebuilt from `board` + `outcomes`.

The join is on the exact `game_id`, so a board row on a duplicate copy of its
game would grade nothing. Since 2026-10-15 `outcomestore.relink_by_player()`
runs first: an ungraded row whose game has no outcome for its player moves to
the one game in its league starting within 30 minutes of the row's
`start_time` that has an outcome for that player and stat (none or several:
left alone). That `board.game_id` can therefore change at settlement.

`is_push` matters: a pushed leg produced no decision — it voids and re-prices
the entry a size down — so it must be excluded from BOTH sides of any rate, not
just the numerator. Every view here already does that.

---

## Operations tables

| Table | What it answers |
|---|---|
| `runs` | Every job execution: start, end, status, error. `status` is `running`/`ok`/`failed`/`declined`. "Did settlement run?" |
| `metrics` | Hourly time series — archive growth, board coverage, stream freshness. Feeds Grafana |
| `watchdog_alerts` | Alert dedup state: what has been pushed, when, how often |
| `entries` | Your placed PrizePicks entries |
| `transactions` | Deposits and withdrawals — the Performance tab's source |
| `account_snapshots` | Balance over time |
| `entry_legs` | **Emptied 2026-09-19** — held 10 rows, stale since 2026-09-10, written by nothing. `shared/payoutaudit.py` reads it and now sees no legs; it audits from `entries` instead |

---

## The views — start here

Fifteen views already encode the correct joins, the push exclusions and the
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
| **`v_edge`** | **Every line, its price, its movement, and the result.** Start here for the timing/edge question — see its own section below |
| `v_edge_latest` | One row per series per book, the last state before the game. Use this one for hit rates |
| `v_board_vs_books` | ⚠ **Returns nothing.** Its `quotes` side was emptied 2026-09-19 (see above). `v_edge` is what it was reaching for |
| `v_pp_line_moves` | Every `pp_line_history` move with `step`, `hours_to_start` and `flip` -- 1 on a move that an adjacent move undoes (A -> B -> A). **Read `flip = 0` for any line-movement question**; see `pp_line_history` below |

### Coverage and health

| View | Question it answers |
|---|---|
| `v_coverage_by_date` | How much got graded each slate. **The rate here is standard-only on purpose** — a pooled rate across tiers describes no bet anyone can place |
| `v_board_open` | The board, filtered to games that have not started |
| `v_games`, `v_players` | Readable dimensions with names joined in |
| `v_job_health` | Per-job: last run, failures, how late. `orphans` counts `running` rows older than `runlog.ORPHAN_MIN_AGE_S` (3h) — a job running right now is not one. `declined` counts runs that *refused* to act (status `declined`) and is NOT part of `failures` — a guard working is not a fault; see `runlog.Run.decline` |
| `v_runs` | Individual job executions |
| `v_stream_health` | ⚠ **Frozen.** Per-sport live feed freshness, but its `stream_rows.*` / `stream_useful_pct.*` inputs were written by `run/stream.py` and stop at 2026-09-11 — the 35 rows it returns are that day's, with `age_m` in the tens of thousands. The live reading is `/api/health` and the Control tab |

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

## `v_edge` — every line, its price, and what happened

**In `board.db`. Live. Nothing to build, nothing to refresh.** If DBeaver is
already connected to `board.db`, this is there now.

```sql
SELECT * FROM v_edge WHERE player = 'Cam Edwards' ORDER BY time_to_game_hrs DESC;
```

| Column | Meaning |
|---|---|
| `id` | `projection_id` — PrizePicks' key, one per player per stat **per game** |
| `series_id` | the safe partition key: `id`, falling back to player+market+start_time |
| `player`, `league`, `stats`, `market`, `sport` | who and what |
| `board_line` | the raw PrizePicks line |
| `pp_line` | **the line you would actually bet** — flash sale applied |
| `tier`, `board_source` | `standard`/`demon`/`goblin`; `scrape` or `live` |
| `book`, `book_line` | which book, and its number |
| `over_american`, `under_american` | the prices `fair_prob` was devigged from |
| `time_to_game_hrs` | hours to first pitch, negative once underway |
| `fair_prob` | devigged P(over), **at the book's line** |
| `edge` | how far PrizePicks sits from the book |
| `pp_side` | the side this app would take, accounting for the gap |
| `held_minutes` | how long this state lasted before the next one |
| `result` | 1 = over hit, 0 = under, **NULL = not graded** |
| `actual_value`, `is_push` | what the player did; whether it voided |

### How it stays small

`line_moves` stores a row only when something **actually changed**. The same
quote re-arrives every few seconds, so a line held for six hours is ~300
identical observations. Replaying the whole archive: **9,063,514 observations
→ 79,718 states, 114x.** That is what makes this viable in SQLite, and it
loses nothing — 300 identical rows say exactly what one row plus the next
row's timestamp says, which is what `held_minutes` computes.

**`book` includes DFS pick'em apps on rows written before 2026-10-15** --
`underdog` and `sleeper` were 13-58% of all observations per day. The
websocket rows carry no `is_dfs_flat_payout` flag, so BoardLive admitted them
as if they were sportsbooks; `BoardLive.ParlayProtocol` now excludes them by
name. For any book-consensus analysis, add
`book NOT IN ('prizepicks','underdog','sleeper','pick6','betr','dabble')`.

Written by `BoardLive.MoveRecorder` (Elixir) at match time, INSERT-only. The
JSONL archive stays the complete record; this is a smaller index into the same
facts and can be rebuilt from it:

```bash
python -m run.backfill_moves --dry-run    # see the compression first
python -m run.backfill_moves              # idempotent, resumes by watermark
```

### `v_edge` vs `v_edge_latest`

- **`v_edge`** — one row per **change**. This is the movement question.
- **`v_edge_latest`** — one row per series per book, the **last state before
  the game**. This is the "how did these bets do" question. Averaging over
  `v_edge` instead weights a projection by how often its line moved.

```sql
-- Does a softer PrizePicks line actually pay?
SELECT CASE WHEN edge = 0 THEN 'exact'
            WHEN edge < 0.05 THEN '0-5%'
            WHEN edge < 0.15 THEN '5-15%' ELSE '15%+' END AS gap_band,
       COUNT(*) AS bets,
       ROUND(AVG(CASE WHEN pp_side = 'Over' THEN result ELSE 1 - result END), 4) AS hit
FROM v_edge_latest
WHERE result IS NOT NULL AND is_push = 0
GROUP BY 1 ORDER BY 1;
```

### ⚠ Never partition on `id` alone — use `series_id`

`projection_id` is NULL before 2026-09-19, and **SQLite treats NULLs as EQUAL
in `PARTITION BY`** (unlike in `=`). So a window partitioned on `id` puts every
older row into one partition per book, silently merging different players.
That bug reported an 8-hour hold as `0.0` minutes and collapsed 79,718 states
into 2,036 "bets" — a number that looks entirely plausible and is 14x wrong.
`series_id` exists to be the thing you partition on.

### What is still NULL, and why

Measured on the 995 rows written in the first minutes after the deploy:
`id`, `stats`, `player_id`, `board_source`, `over_american` and
`under_american` are **0% NULL**. What remains:

| Columns | Why | When it fills |
|---|---|---|
| `over_american`, `under_american`, `board_source` | **live since the 2026-09-19 15:25 deploy** — 100% populated on rows written after it | done; rows archived BEFORE it stay NULL and cannot be backfilled (the prices were never recorded) |
| `id`, `player_id`, `stats` | join keys added 2026-09-19 | already filling; ~92% NULL on older rows |
| `result`, `actual_value`, `is_push` | grading runs through `games`, and a leg grades the morning after its game | NFL and CFB schedules arrived 2026-09-22 (`run/sync_games.py`, three sources), so these now fill for them too — what is left NULL is a leg whose game was never linkable |

### The DuckDB file is gone (and how to get it back)

`data/analysis.duckdb` was deleted on 2026-09-19 — `v_edge` in `board.db`
answers the same question live, with no build step. `run/build_analysis_db.py`
still works and recreates it in about a minute:

```bash
python -m run.build_analysis_db
```

The one thing it still offers that `v_edge` does not is **every observation**
rather than only the changes — useful if you specifically want the
un-deduplicated tick history rather than the 114x-smaller state series.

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
2. **`graded_legs` is no longer MLB-only** — that stopped being true on
   2026-09-22, when `sync_games` gained ParlayAPI and ESPN as schedule sources
   and `run/settle_espn.py` started attaching non-MLB box scores. It now holds
   146,355 legs over 421 distinct games in five leagues: MLB 86,723 legs / 179
   games, NFL 23,701 / 47, CFB 16,387 / 126, WNBA 14,849 / 40, NHL 4,695 / 29.
   A leg still grades the morning after its game, so today's slate is empty
   until then.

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
| `game_id` | one game | `graded_legs`, `outcomes`, `games` (all leagues since 2026-09-22) |
| `pp_start_time` | one game | every archived row, 100% |

`projection_id` is PrizePicks' own key and they issue a **new one per game** —
verified unique across all 146,355 rows of `graded_legs` (re-checked 2026-10-04; it was 4,734 rows when this line was first written). So any join on it is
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
SELECT job, runs, failures, declined, orphans, last_run, age_h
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
   comparing like with like — or, for `line_match = 0` rows recorded since
   2026-10-14, use `shift_prob_over`, the estimate at the PrizePicks line.
5. **Do not pool hit rates across tiers.** Standard sits near 0.50, demon near
   0.20, goblin near 0.65. A blend describes no real bet.
6. **A join through `games` silently drops whatever is unlinked.** `games`
   covers every league now, but not every board row reaches a fixture —
   ParlayAPI's inconsistent CFB team names leave some `game_id` NULL. An inner
   join through it under-counts rather than erroring; `LEFT JOIN` and count the
   NULLs if the size of the gap matters to the answer.
7. **A player plays again tomorrow.** Grouping or joining on player + stat
   alone merges two different bets: 3,069 player/stat pairs in `board` span
   more than one game date right now. Add `game_date`/`game_id`, or join on
   `projection_id`, which is already scoped to one game. See
   [the section above](#one-players-stat-in-two-different-games-never-merges).
