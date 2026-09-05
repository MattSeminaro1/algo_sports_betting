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

## The five jobs, in order

```
10:00  sync_games       MLB schedule  ->  games + teams
17:00  daily (scan)     scrape board  ->  board rows + matched_latest.jsonl
17:10  snapshot_lines   matched       ->  closing_lines   (MUST be pre-game)
10:20  settle_outcomes  box scores    ->  outcomes        (next morning)
 --    measure          all of it     ->  hit rates, calibration, EV
```

**The ordering is not stylistic. Each step depends on the one above it:**

| step | depends on | what happens if it runs early |
|---|---|---|
| `sync_games` | nothing | — |
| board scrape | `sync_games` | rows store with `game_id` NULL and grade to nothing until a later scrape links them (self-healing, but a wasted day) |
| `snapshot_lines` | the scan, **and the games not having started** | stores **nothing**, silently, forever — see below |
| `settle_outcomes` | `sync_games` | box scores have no game to attach to |
| `measure` | all of the above | reports an empty archive |

### Why games come from the schedule and nothing else

A board row names the player's team and, in `description`, the **opponent**. It
says nothing about venue — `TB` against `NYM` reads identically whoever is
hosting. A game created from that has a 50/50 orientation, and the wrong half
become duplicates the moment the real schedule arrives with home and away the
other way round: two ids for one game, both plausible, every join silently
splitting between them.

So `sync_games` is the only thing allowed to **create** a game, because MLB's
schedule is the only source that knows which team is home. Everything else
links (`identity.link_game`).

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
- **one-sided quotes** — cannot be devigged.

The per-leg bar is **55.03%**, not 50%: three coin flips at 6x return 0.75.

---

## Backfilling

```powershell
python -m run.backfill            # every raw snapshot in data/raw
```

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
