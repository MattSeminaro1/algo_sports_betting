# The measurement pipeline

How a PrizePicks line becomes a graded result, and why the jobs run in the
order they do.

Until 2026-09-03 this project could price a slate but could not tell you
whether its prices had been right. The board was scraped, matched against
books, reported on — and then overwritten. Nothing joined a line to what
actually happened, because nothing gave a player, a game or a team an identity
that survived across three systems that name them three different ways.

That is what this pipeline is.

---

## The measurement jobs, in order

```
10:00  sync_games       MLB StatsAPI + ParlayAPI + ESPN  ->  games + teams
 /10m  poll_board       ParlayAPI prizepicks  ->  board rows (source parlayapi)
                        + pp_line_history, match -> matched_latest.jsonl
                        (with fallback books for NHL/WNBA),
                        snapshot -> closing_lines (so the LAST pre-game poll
                        is the closing line)
17:00  daily (scan)     board (parlayapi while board_source says so, else the
                        scrape) -> board rows + matched_latest.jsonl
17:10  snapshot_lines   matched       ->  closing_lines   (MUST be pre-game)
10:20  settle_outcomes  MLB box scores       ->  outcomes  (next morning)
10:35  settle_espn      ESPN box scores      ->  outcomes  (the other leagues)
10:50  backfill         data/raw + both of the above  ->  graded_legs
 --    measure          all of it     ->  hit rates, calibration, EV
```

`backfill` is not optional and not a recovery tool. `materialize_graded` joins
`outcomes` to the LIVE `board` table, and every scrape prunes the board past
~36h, so by the time settlement runs the next morning the rows the join needs
are already gone. Measured 2026-09-26, the 09-23 slate held 1,170 graded legs
before this job and 9,155 after. `install_tasks.ps1` carries the full table.

**Backfill cannot rebuild a poller row**, because it replays only scraped
`pp_board_*` snapshots. So since 2026-10-15 `boardstore.prune()` spares a
`parlayapi` row that is `removed`, linked to a game and not yet in
`graded_legs` for up to 7 days (`UNGRADED_KEEP_S`): a missed settlement
morning -- the 2026-10-14 reboot skipped every daily task -- delays its grade
instead of losing it.

**Settlement can re-point a board row's game.** College identity leaves one
kickoff with several `games` rows, and ESPN's box score lands on only one, so
`materialize_graded` first runs `outcomestore.relink_by_player()`: a row whose
game holds no result for its player moves to the single same-league game
within 30 minutes of its start that does.

The full registered set is twenty-four jobs, not seven -- `run/doctor.py`'s
`EXPECTED_TASKS` is the list, and `tests/test_doctor.py` holds it equal to
`install_tasks.ps1`'s `$Jobs`. The seven above are the ones whose ORDER is
load-bearing.

**`daily` is the exception, and it is scheduled.** The 17:00 scan runs as the
task **"PrizePicks Daily 5PM CT"** (daily at 17:00 since 2026-09-09), which was
registered outside `install_tasks.ps1` and is therefore absent from
`EXPECTED_TASKS` — so neither `run/doctor.py`'s task check nor the installer
mentions the one job every other job here depends on. It is NOT run by hand;
comments in `install_tasks.ps1` said so until 2026-10-03 and that word is why
nobody expected a 17:00 failure to be noticed. `run.watchdog`'s
`check_task_ran` does watch it — by name, `watchdog.TASK_NAME`, and that one
task only, which is how the 10-02 exit code surfaced at all — and since
2026-10-03 the scan also opens its own `runs` row, so `v_job_health` answers
the same question from the inside.

**The ordering is not stylistic. Each step depends on the one above it:**

| step | depends on | what happens if it runs early |
|---|---|---|
| `sync_games` | nothing | — (its three sources are independent: since 2026-11-01 one failing — MLB StatsAPI DNS on 10-30/10-31 — no longer skips the others; the run still records `failed`) |
| board scrape | `sync_games` | rows store with `game_id` NULL and grade to nothing until a later scrape links them (self-healing, but a wasted day) |
| `snapshot_lines` | the scan **having refreshed `matched_latest.jsonl`**, and the games not having started | stores **nothing**, silently, forever — see below |
| `settle_outcomes` / `settle_espn` | `sync_games` | box scores have no game to attach to |
| `backfill` | both settle jobs | replays boards with no outcomes to grade them against |
| `measure` | all of the above | reports an empty archive |

### Why games come from a schedule and never from a board row

A board row names the player's team and, in `description`, the **opponent**. It
says nothing about venue — `TB` against `NYM` reads identically whoever is
hosting. A game created from that has a 50/50 orientation, and the wrong half
become duplicates the moment the real schedule arrives with home and away the
other way round: two ids for one game, both plausible, every join silently
splitting between them.

So `sync_games` is the only thing allowed to **create** a game, because it is
the only path that reads a source stating home and away outright. Three do:
MLB's StatsAPI (and nothing else may create an MLB game, because MLB
`outcomes` resolve to its gamePks), ParlayAPI's `/events` for upcoming
fixtures in every other league, and ESPN for games already played -- ESPN
states `homeAway` per competitor, which is what qualifies it to create rather
than merely link. Everything else links (`identity.link_game`), which returns
`None` instead of creating when it cannot tell two candidates apart. ParlayAPI's
`/events` also lists NBA events that are not games (see SCHEMA.md); they make
`games` rows too, and the team-and-date lookup `snapshot_lines` uses prefers
the one row another source or a board row corroborates.

### Why `snapshot_lines` must run before first pitch

`linestore` refuses a quote taken after its game started. An in-play quote is
priced with the outcome partly known — a batter already 2-for-2 is quoted
differently — and letting one overwrite the pre-game number would make the
books look clairvoyant and every "beat the closing line" measurement worthless.

The failure mode is silent and total: a job that drifts past the games stores
**nothing** while exiting 0 every night, and the loss is unrecoverable —
`matched_latest.jsonl` is overwritten by the next run and the pre-game
consensus is gone. `run.watchdog`'s `check_closing_lines` exists solely to
catch this.

### And why running on time is not enough either

`snapshot_lines` reads a file; it does not scrape. If the 17:00 `daily` scan
dies before writing `matched_latest.jsonl`, the 17:10 run is perfectly punctual
and still collects nothing — it re-reads **yesterday's** slate, re-upserts rows
already stored, and `frozen` is 0 because yesterday's quotes genuinely were
taken before yesterday's first pitch. That is 2026-10-02: the scan died at
17:05:46, the snapshot recorded `{"slate": "2026-10-01", "frozen": 0}` with
status `ok`, and 1,095 legs over 7 games were never collected.

Two things close that gap, both from 2026-10-03:

- `daily` **has a `runs` row now**. It was the only job in the ordered list
  above with no `runlog.track()` call anywhere in `batch_pickem/`, so a crash
  in the job everything else depends on could not be counted as a failure by
  anything. `matched_age_h` on that row is the age of `matched_latest.jsonl`
  when the scan ended — ~0 healthy, ~24 on 10-02.
- `snapshot_lines` records a **failed** run when its input slate is not today.
  An explicit `--file` or `--date` is exempt: a backfill over an old slate is
  the point of those flags, and that is also how a missed day is recovered
  while the file is still on disk.

---

## The two rules everything rests on

### 1. Store the value, never the verdict

An `outcomes` row holds `Busch, hits, 1` — not `won`. Store the value and every
line grades retroactively: both sides, every rung of the ladder, demon and
goblin tiers, and any rule invented later. Store a verdict and the information
is gone for good; you can never re-ask what would have happened at 1.5 having
recorded the result of a bet at 2.5.

### 2. Resolve identity once, on write

`name_key()` normalises a string. It is not an identity — MLB has carried two
Will Smiths at once and both normalise to `will smith`. `shared/identity.py`
maps *(source, its key) → an internal id* at write time, so every read joins on
a key that is exact by construction and nothing fuzzy-matches at query time.

**It refuses rather than guesses.** Two known players, name matches, team does
not separate them → returns `None` and files both candidates in
`identity_conflicts`. A wrong link is permanent and invisible; a missing one is
a gap you can see and `split_player` can repair.

---

## Point-in-time discipline

Every store takes an **`observed_ts`** — when the data was *seen*, not when it
was filed. They coincide on a live run and diverge completely on a backfill.

- `boardstore.upsert(..., observed_ts=)` — defaults to the file's mtime in
  `import_jsonl`. Stamped with *now*, a snapshot from last Tuesday claims we
  knew those lines today, which reads as knowing them **after** the games, and
  the whole import correctly grades to nothing.
- `linestore.record_many(..., observed_ts=)` — the freeze compares the *quote's*
  time to first pitch, not the clock's. Testing `now` would refuse every
  historical row the moment its game ended, making backfill impossible.

And the join that needs it:

```sql
WHERE b.updated < CAST(strftime('%s', g.commence_time) AS REAL)
```

A board row refreshed **during** a game is priced against an outcome that has
already happened. Include it and the model looks brilliant in testing and loses
money live, with the arithmetic correct the whole way. `outcomestore.graded_legs()`
carries this clause; copy it or use that function.

*(That `CAST` is load-bearing: `b.updated` is REAL and `strftime('%s')` returns
TEXT, so without it the comparison is silently false for every row.)*

---

## Reading the output

`python -m run.measure`

```
standard   50.2% over   n= 1,807   (19 push)   z= +0.2 vs 50%
goblin     65.5% over   n= 6,642   z=-14.1 vs 73%   <<<
demon      19.0% over   n=30,399   (no null)
```

- **standard** is compared to 50% — a standard line is meant to be a coin flip
  and the payout assumes it.
- **`n` counts DECIDED legs.** A push is neither a win nor a loss — the leg
  voids and the entry re-prices one size down — so it is reported beside the
  rate and excluded from it. Leaving it in the denominator can only ever lower
  the number, which is how this line read 49.7% while `boardedge` and every
  `is_push = 0` view read 50.2% off the same archive.
- **goblin** is compared to `IMPLIED_GOBLIN_PROB` (0.732), which was *derived*
  from house-edge algebra and never observed. Treat a deviation as "either
  goblins are overpriced or that constant is wrong" — the EV table below the
  rates settles it either way, because it inverts the **measured** rates.
- **demon** gets no null on purpose. Its multiplier varies per projection and is
  **not in the feed** — `adjusted_odds` is a boolean flag, confirmed against the
  raw payloads. A constant there would read like a measurement and be nothing of
  the kind.

### Sample size is counted in games, not legs

Nine hitters in one low-scoring game miss together. 112 legs from a single game
is one observation wearing a large `n`, and a z computed over it invents
confidence out of correlation — wrong in the direction that manufactures
findings, which is the direction that costs money. Book calibration needs 30+
distinct games before it will judge, and says so plainly when it has fewer.

---

## What cannot be priced

`/api/recommendations` refuses four kinds of leg, and the first is the one that
matters:

- **demon and goblin** — the multiplier is unknown, so EV is not computable.
  The first build of that endpoint priced demons at the standard 6x and
  recommended a 3-pick at **+416% EV**: three demon UNDERs at 0.5 stolen bases,
  which the books correctly price near 94%. Every probability was right; the
  multiplier was fiction.
- **single-book quotes** — one book is a quote, not a consensus, and dispersion
  is undefined for one source.
- **lines the book did not price** (`line_match = 0`) — a devig is a probability
  *at its own line*. Against a different rung it is not a probability at all.
  Since 2026-10-14 `batch_pickem/line_shift.py` *estimates* one at the
  PrizePicks line (bracket between two book points, else a normal shift for
  yardage and points, a negative binomial for counts) into `shift_prob_over`, and `snapshot_lines` freezes it into
  `closing_lines` so it can be graded. Those legs are still excluded from
  plays: the backtest is close to calibrated since 2026-10-15 but mostly on
  goblin/demon rungs, and they enter
  only if a person sets `line_shift_legs: true` after reading
  `python -m batch_pickem.line_shift --calibration`. Until then they appear in
  the report's section 4 watchlist and nowhere else.
- **one-sided quotes** — cannot be devigged.

The per-leg bar is **55.03%**, not 50%: three coin flips at 6x return 0.75.

---

## Backfilling

```powershell
python -m run.backfill                          # every MLB snapshot in data/raw
python -m run.backfill --all-leagues --limit 6  # what 10:50 runs nightly
```

`--league` defaults to `MLB`, so the bare command replays MLB and nothing
else; `--all-leagues` is what the scheduled job passes.

Rebuilds games, boards and outcomes from `data/raw` rather than
`board_latest.jsonl`, because re-normalising the untouched JSON:API payloads
recovers fields the flattener did not keep when they were written — `game_id`
above all, which `parse.py` only started keeping on 2026-09-03.

That is the general argument for retaining raw payloads: **a parser improves and
history improves with it.**

---

## Registering the jobs

```powershell
.\install_tasks.ps1
```

Registers every task and then verifies against Task Scheduler rather than
trusting its own success messages — six tasks once printed "registered" without
existing. Task names contain no colons; Task Scheduler treats `:` as a
namespace separator and rejects the name with a bare "The parameter is
incorrect".
