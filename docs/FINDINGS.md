# What this archive has established

Measured facts about the PrizePicks board, so the next session does not
re-derive them — and, where a belief turned out to be wrong, what replaced it.

Every number here was regenerated from the database on **2026-09-05** rather
than transcribed from notes. Transcription is how a measurement becomes
folklore, which is most of what the work below was correcting. Each section
names the function that recomputes it; if a figure and its function disagree,
**the function is right and this file is stale**.

Archive at time of writing: **31,521 graded legs across 67 games**,
2026-08-29 to 2026-09-03.

---

## 1. The board is three populations, not three tiers

`shared/views.py :: v_tier_sides` · `run.query --example tier_rates`

PrizePicks sends `allowed_wager_types` on every projection. It was parsed into
nothing until 2026-09-05, and without it the largest tier on the board is an
average of two populations that behave nothing alike:

| tier | takeable sides | legs | over rate | your bet's rate |
|---|---|---|---|---|
| demon | **over only** | 10,961 | 9.1% | **9.1%** — forced |
| demon | under_or_over | 13,653 | 27.7% | 72.3% on the under |
| goblin | over only | 1,256 | 67.2% | 67.2% |
| goblin | under_or_over | 4,042 | 65.5% | 65.5% |
| standard | over only | 82 | 53.7% | 53.7% |
| standard | under_or_over | 1,313 | 49.9% | 50.1% |

**An over-only demon is a bet you are forced onto that loses ten times in
eleven.** Two thirds of the archive is demons, so the blended "demon 19.4%"
that this project quoted for weeks described neither half of itself.

Goblin and standard are each ONE population — their halves agree within two
points — which is what makes the demon split a finding rather than an artifact
of slicing.

**Not a conclusion:** the 72.3% under on both-sides demons is *not* a bet.
Which side carries the demon payout is not in any captured data.

---

## 2. Nothing on the standard board deviates from a coin flip

`shared/boardedge.py :: summary()` · view `v_stat_edge`

> no stat deviates from a coin flip (11 testable, largest |z| = 0.94 on hits)

Eleven stat types with 20+ games each. This is the cheapest edge search
available — no book, no closing line, so it runs on the whole archive — and it
finds nothing.

`z` counts **games, not legs**. Legs inside one game share a pitcher, a park
and a game script: 100 legs across 4 games at 72% overs is z = 4.4 on legs and
0.88 on games. The first looks like a discovery and is four afternoons. This
project once reported a 14–36 point calibration gap measured off 112 legs that
were all one game.

### And the bar it would have to clear

`shared/boardedge.py :: required_edge()`

| entry | quote | need per leg | board gives | short by |
|---|---|---|---|---|
| 2-pick | 3.00x (p25) | 57.7% | 50.3% | **7.4 pts** |
| 3-pick | 5.50x (p25) | 56.7% | 50.3% | **6.3 pts** |

Priced at the 25th-percentile quote, not the headline multiplier, because §3.

---

## 3. The multiplier cannot be predicted before placing

`shared/payoutaudit.py :: quote_distribution(), corroboration(), ev_band()`

`POWER_MULT` says a 3-pick pays 6.0x. Across 55 entries carrying the quote the
app actually gave:

- exact on **55%** of entries; the priced table runs **+3.5%** optimistic overall
  and **+7.3%** on 3-picks
- 3-pick quotes range **3.25x to 6.20x**
- **two identically composed all-standard 3-picks were quoted 6.00x and 5.50x**

That last one is decisive: no table keyed on (size, tier composition) can
produce both. `GOBLIN_MIX_MULT` and `CORRELATED_3PICK_MULT` are not an
incomplete explanation, they are the wrong *shape* of explanation. The board
payload carries `odds_type` per projection and **no payout table**, so there is
nothing to read either.

Best lead, n=3, recorded as `reduction_evidence()` and deliberately **not** as a
constant: both 5.50x entries held a same-team pair with mechanically
overlapping stats (`Runs` × `Hits+Runs+RBIs`); the same-team pair quoted at full
6.00x held `Total Bases` × `Hits`.

### Which multipliers have ever been observed

| size | priced | evidence |
|---|---|---|
| 2-pick | 3.00x | 28 quotes |
| 3-pick | 6.00x | 27 quotes |
| 4/5/6-pick | 10 / 20 / 37.5x | **never quoted** — published table |
| any flex | `FLEX_MULT` | **never placed** — all 60 entries are `prizepools` |

A table demonstrably wrong on the sizes that *can* be checked is not more
trustworthy on the sizes that cannot.

### A push is not a refund

`full_payout_multipliers` is indexed by how far the entry fell short, and
`ladder[0][0]` equals `amount_to_win / amount_bet` on all 59 entries. The lower
rungs are where a **pushed** leg lands you: the leg is removed and the entry
re-prices as the smaller one, so a 3-pick quoted at 6.0x pays 3.0x and still
reports `is_perfect_lineup`. Three such demotions have cost **$106**.

---

## 4. Correlation is real, small, and not comparable across tiers

`shared/correlations.py :: stats(), stability(), replicates()`

**Lift is bounded by `1 / max(p_a, p_b)`.** A 21%-base-rate tier can reach 4.8
where a 50% tier cannot exceed 2.0, so pooling tiers does not average two
estimates of one quantity — it mixes quantities with different ceilings, and
the larger population wins:

| relationship | pooled | demon | **standard** (what gets bet) | goblin |
|---|---|---|---|---|
| same_player | 1.470 | 1.904 | **1.337** | 1.173 |
| same_team | 1.064 | 1.151 | **1.049** | 1.011 |
| opponent | 0.996 | 1.000 | **1.016** | 0.998 |

Each measured twice, on the two halves of the archive:

- `same_player` 1.3552 → 1.3146 — holds
- `same_team` 1.0298 → 1.0742 — holds, but the **spread (0.044) is the size of
  the whole effect (0.049)**
- `opponent` 0.9823 → 1.0570 — **flips across independence**, which is
  `FLAT = 0.02` earning its keep by flattening it to exactly 1.0

Stat-pair *detail* is licensed per tier by its own split-half test
(`correlation_replication`). Standard tier has **zero testable pairs**, so it
uses the coarse relationship lift and cannot reach for `Home Runs × RBIs = 3.57`
— a demon result.

### Football is the exception: role pairs replicate where stat pairs do not

`shared/correlations.py :: football_stacks()` · `python -m shared.correlations --football`

The pooled `same_team` lift averages football pairs that behave in opposite
directions. Split by ROLE (QB / receiving / rushing) instead of by stat, on
standard legs, same team, halves by game date (2026-10-15):

| role pair | league | games | both over | both under |
|---|---|---|---|---|
| QB × receiving | NFL | 75 | **1.127** (1.170 / 1.096) | **1.148** (1.163 / 1.130) |
| QB × receiving | CFB | 150 | **1.153** (1.157 / 1.149) | **1.170** (1.188 / 1.148) |
| QB × rushing | NFL | 75 | **0.929** (0.883 / 0.958) | **0.935** (0.910 / 0.956) |
| QB × rushing | CFB | 148 | **0.930** (0.970 / 0.867) | **0.941** (0.972 / 0.901) |
| receiving × rushing | NFL | 75 | 0.970 (0.977 / 0.964) | 0.971 (0.977 / 0.966) |

A QB's yards ARE his receivers' yards, so that stack is mechanical, which is
why it replicates where pair-specific lifts (r = 0.027) never did. A QB and
his running back split one game script, so they move AGAINST each other --
the correlated play there is QB over with RB under, not both over. Receivers
are a wash. **Measured, not priced**: nothing in the entry builder reads these
yet, and BoardLive's pooled same_team lift (1.189) still applies to a
QB × RB pair whose measured lift is below 1. *(2026-10-20: no longer for
standard legs. The daily re-measure put standard same_team at 1.020 over
~225k pairs, split halves 1.032 / 1.010, inside the 0.02 band BoardLive
treats as independence, so a standard QB × RB pair now gets no boost;
mixed-tier pairs still take the pooled 1.066.)*

---

## 5. The record so far means less than it looks

`research/perfstats.py :: verdict(), reconcile()`

46 settled entries, **ROI +22.1%**, verdict:

> suggestive, far from established

A 90% bootstrap interval runs −23% to +70% — 93 points wide, which is what a few
dozen parlays buys. Against a random entry on this board (−26%) a run this good
happens ~4.7% of the time by luck alone. And the baseline is the wrong one in a
knowable direction: these entries were *selected*, and the mix is multi-tier
while −26% is standard-only.

**Entries explain only 58% of the returns the ledger recorded.** The ledger is
the bank record and is the one to believe; the shortfall is missing scrape rows,
not missing money — but every split is computed on that 58%.

Behavioural facts (`research/behavior.py`): 31 deposits totalling $925 across 34
days on 23 distinct days — near-daily funding, **not a persistent bankroll**, so
a fractional-Kelly rule is not currently expressible. Stake is **flat** after a
win vs a loss ($14.06 / $13.57). Median time to settle 4.5h.

---

## 6. What is still not measurable

`shared/calibration.py :: coverage("standard")`

Book calibration for the tier the engine prices: **24 legs across 4 games**,
against a 30-game gate. Not "no edge found" — *not yet askable*.

Closing lines freeze at first pitch and results land after, so the two sides are
offset by about a slate and the overlap grows roughly a game-day at a time.
Pooled the sample looks like 420 legs, but it is **72% demon**, and `line_match`
selects a peculiar subset per tier: a demon line equal to the book's line is a
demon PrizePicks chose *not* to make hard.

Also blocked: **leg-level attribution**. The ledger names every leg of all 60
entries (`entries.leg_ids`), but 129 legs across 51 entries have no player or
line because only a signed-in fetch carries them. Until they land, nothing can
say *which* leg lost an entry. Prediction ids are a different id space from
board projection ids — 0 of 152 match — so this cannot be closed by joining.

---

## 7. Three independent reasons to stay on standard tier

Worth stating together, because they were found separately and agree:

1. **Outcome** — over-only demons are a forced bet hitting 9.1% (§1).
2. **Payout** — the demon multiplier is not in any captured data, and even the
   observable multipliers are unpredictable (§3).
3. **Pricing** — the devig method choice moves a fair probability by 0.0029 at
   p≈0.5 and **0.0322 at p≈0.1** (`fairvalue.method_sensitivity()`). At demon
   probabilities the book number is method-dependent to within a third of its
   own value; at standard probabilities the choice is worth a third of a point.

---

## 8. Failure modes this codebase keeps producing

Each is now guarded by a test, because each happened more than once.

| pattern | guard |
|---|---|
| A demon statistic applied to a standard bet — hit rate, lift, the licence for finer lift, calibration, the query examples | `tests/test_query_examples.py` — no example may average `over_hit` without naming a tier |
| A check watching a proxy: settlement freshness from a dead JSONL, task health from names not results | `tests/test_doctor_health.py` |
| An explicit column list forgetting a new column (`wager_sides` was missed in three) | `tests/test_column_surfaces.py` |
| `CREATE VIEW IF NOT EXISTS` silently ignoring every later edit | `tests/test_calibration_tier.py` — all views DROP first |
| A constant nobody checked, or that reaches nothing while reading as belief | `tests/test_corroboration.py`, `tests/test_payout_reachability.py` |
| Counting legs where games are the sample | `boardedge`, `calibration`, and the example-query rule |

---

## 9. Open, and worth doing next

- **Fetch the missing legs** — `python -m prediction.pp_account --login`. Unblocks
  leg-level attribution (§6) and grows every account-side split.
- **Let calibration reach 30 games** — arrives on its own, roughly a slate a day.
- **Establish which side of a both-sides demon is payable.** If the under of a
  demon pays anything near the standard rate, §1's 72.3% becomes interesting.
  Currently unanswerable from captured data.
- **Price football stacks by role, not by the pooled same-team lift** -- see
  §4's football table. The next step is the forward record: grade QB ×
  receiver pairs on the poller's boards for a few weeks before anything
  recommends them. Since 2026-10-15 that record has a command:
  `python -m shared.correlations --football --forward` lists each role pair's
  lift on games dated after 2026-10-13 (`FORWARD_AFTER`, the last date the §4
  table saw) beside §4's numbers, frozen in `MEASURED_2026_10_15` so a later
  re-run cannot fold forward games into the prior. First read, 2026-10-15
  13:30: no NFL games yet, CFB 3 games -- nothing to read. Meanwhile the live
  app still gives a QB × RB pair the pooled same-team lift (1.189) though it
  measures 0.93; that is a pricing decision, left to a person. (Since the
  2026-10-20 re-measure, standard same_team is 1.020 and applied as 1.0, so
  this now only affects mixed-tier pairs, at the pooled 1.066.)
- **Line-shifted legs: measured, not yet trusted.** `batch_pickem/line_shift.py
  :: backtest()`, 2026-10-14, after the NHL fix below: 2,755 mismatched
  closing lines over 118 games (all tiers). Brier 0.195 against 0.267 for the
  unshifted book price, so the shift carries real information; but
  predictions ran 4-5 points high (0.81 -> 0.77, 0.71 -> 0.68) and the
  0.60-0.65 bucket hit 0.51 over 43 games. Poisson was the worse half, as
  overdispersed counts predict -- and on 2026-10-15 counts moved to a
  negative binomial whose dispersion is fitted on EXACT-line rows by
  likelihood of the realised value (`fit_dispersion`: pooled r = 3, MLB 3,
  NHL effectively Poisson). Re-run on 2,765 lines over 120 games: predicted
  0.63 / 0.71 / 0.80 hit 0.63 / 0.69 / 0.81, Brier 0.1951 -> 0.1936. Close to
  calibrated, but on a sample that is mostly goblin/demon rungs; the forward
  record (`--calibration`) still decides whether `line_shift_legs` is set.
- **ParlayAPI's PrizePicks feed is a rolling, partial view.** Measured
  2026-10-14 on NFL, four pulls a minute apart: each response is rebuilt from
  5-8 collector batches, standard keys swung 740 -> 825 -> 796, and 15-25% of
  them swapped out per minute with no PrizePicks change behind it. Back-to-back
  pulls seconds apart are identical, so it is the collector, not sampling.
  Consequences built into `batch_pickem/parlay_board.py`: a line is pulled only
  after 2 hours unseen, consumers read the union of that window, and an older
  straggler cannot move a line back. The window started at 30 minutes and was
  wrong: over the first 1.9 hours, 5,849 of 9,557 logged pulls re-opened after
  a median 50 minutes absent (p99 61-80, max 90) -- the collector refreshes
  parts of the feed on a roughly hourly cycle. Pull and open rows before
  2026-10-15 02:00 CDT (`pplinestore.RELIABLE_FROM_TS`) are unreliable for that
  reason. Any analysis of `pp_line_history` should treat a move that
  reverses within ~10 minutes as suspect. **Two hours is still too short
  overnight:** 02:00-04:40 on 2026-10-15, 907 of 3,383 pulls came back --
  847 of them CFB, all 907 at the line they left with -- after 200-250
  minutes away (the window capped what could be seen, so the real maximum is
  longer). The window is NOT widened, because the 17:00 report reads the live
  union and a longer one keeps genuinely pulled lines in it; instead a pulled
  line seen again is logged as event `return`, not `open`, so pull analysis
  can drop those pairs.
- **Does PrizePicks move toward the books? Not answerable yet -- now
  recorded.** Of the first 653 standard moves, only 91 had a book quote in
  `line_moves` within 6 hours (the live app matches far fewer props than the
  poller); of those, 40 moved toward the book median, 8 away, 36 moved off a
  line that already equalled it. Too thin and too indirect to read. Since
  2026-10-15 06:00 each poll stamps the history rows it writes with its own
  match (`pp_line_history.book_line`, `book_p_over`), about half of them
  priced; SCHEMA.md has the query. Give it a few slates -- and read it
  through `v_pp_line_moves` with `flip = 0`: in the first 17h, 702 of 1,483
  standard moves were one half of an A -> B -> A pair (19.5 / 19.0 thirteen
  times in six hours on one line), none of them a stale row replayed, so
  counted raw they would double the evidence and point nowhere. 781 moves
  remain, 92 with a book price. Three causes are ruled out (a mislabelled
  ladder rung, two standard lines live under one key, the injury note) and
  nothing else in the feed tells the two lines apart; SCHEMA.md has the counts.
- **The live app priced PrizePicks against other pick'em apps until
  2026-10-15.** ParlayAPI's REST rows flag DFS books (`is_dfs_flat_payout`,
  true on every underdog and sleeper row) and the Python matcher drops them;
  the websocket rows carry no flag at all, so BoardLive's consensus took
  Underdog and Sleeper as sportsbooks -- 13-58% of `line_moves` observations a
  day, and the cause of the "underdog 0.5 strikeouts" leg that once ranked
  first with edge 11.0. Now excluded by name on both sides (one list, held
  equal by a test). Any live-app edge or `line_moves` analysis before that
  date is contaminated; filter the DFS books out.
- **NHL goalie saves read as covered and priced nothing until 2026-10-15.**
  "Goalie Saves" maps to the canonical `player_total_saves`, which no book
  quotes; every book that prices saves spells it `player_saves`. The alias
  was deferred on 2026-09-30, when the market had vanished, to "a morning
  it is there"; on 10-15 it was back on six books (bovada, fliff, novig,
  pinnacle, sleeper, underdog) and is now written. The first poll after it
  priced 141 saves props (19 at the exact line, the rest line-shifted;
  pinnacle on 100) and wrote 19 closing lines. None of the six is one of
  the 17:00 report's DAILY_BOOKS, so that report is unchanged -- it quoted
  no NHL props at all on 10-14 -- unless bet365, draftkings or fanatics
  start quoting saves.
- **The live app ranked in-game quotes against pregame lines until
  2026-10-15.** BoardLive's pick pool kept a prop 30 minutes past kickoff,
  but ParlayAPI's PrizePicks feed drops a line at kickoff, so a parlayapi
  row still on the board is the pregame line. Measured on the Elixir match
  archive 20:02-20:05 that night: the 10 largest edges among all matches
  were Seahawks-Broncos props matched after kickoff (novig's live Cooper
  Kupp alternates at 49.5 / 69.5 / 79.5 against PrizePicks' 22.5, "fair"
  0.06). Those were 49 minutes in, past the 30-minute window, so the tab
  had already dropped them; in a game's first 30 minutes the same kind of
  match would have ranked first.
  A parlayapi row now leaves the pool at kickoff, and time to game is
  counted from when the pool is read -- it was stamped once at match time,
  so a prop no book re-quoted read as upcoming after it started. On the
  same 20:02 sample, pregame only: 312 props priced by both apps differ by
  a median 0.002 in P(over) (p90 0.015); the two pick lists still differ
  because the books, the line handling and the entry building differ.
  After the 20:42 deploy, against Python's 21:06 matches: 125 props priced
  at the exact line from the same books differ by a median 0.000 (max
  0.010), and of 290 exact-line props both price, the two pick the same
  side on 28 of the 29 where both say over 52%.
- **One reset connection killed the whole 17:00 report on 2026-10-20.**
  Section 2's lineup fetch got "curl: (35) Recv failure: Connection was
  reset" from statsapi.mlb.com at 17:04, after the match (3,284 props) had
  been paid for; the exception left _build_report, so no report file and no
  push, and section 1's book-priced plays -- which need no lineups -- went
  with it. The same call succeeded when retried by hand that evening.
  fetch_lineups now retries a transport error twice, and each section runs
  isolated: a failure is named in the report and counted as
  `sections_failed`, not fatal. The same weekend, ParlayAPI returned no
  PrizePicks rows from 10:54 to 20:14 on 10-18 (the live app's sockets were
  silent on 6/6 sports at the same time) and timed out or answered 502/503
  on 16 polls on 10-19; those are upstream, and the 72 poll_board failures
  dispatched the SRE agent on 10-18, 10-19 and 10-20. Since 2026-10-20 the
  watchdog counts those errors apart (`watchdog.is_upstream_error`): they
  raise `upstream_failing` daily and, after three failed polls in a row,
  `parlayapi_down` from the pulse, which folds live_feed_stalled and
  poller_stale into itself -- neither dispatches. Replayed on that week's
  run log, job_failing no longer fires and upstream_failing reports
  "poll_board 72x".
- **The 17:00 report saw three books; `daily.py --more-books` gives it
  eleven (2026-10-15, opt-in; on the scheduled run via run_daily.cmd since
  2026-10-20).** Matched at
  23:00 into scratch files, same board, same minute (about 255 credits for both):
  three books matched 6,210 props, 364 standard at the exact line, of which
  287 rested on one book and 77 on two or more; NHL and WNBA got nothing.
  Eleven books matched 8,746, 880 at the exact line, 556 on two or more books,
  NHL 250 and WNBA 236. Against the live app's quotes since 21:00: props both
  price at the exact line went 290 -> 630, same side where both say over 52%
  23/26 -> 36/36, and with the live app averaged across its books, top-20 overlap
  went 3 -> 10. The report itself built one entry each way late at night (no
  +EV entry either way: -11.7% at three books, -1.5% at eleven, sharing one
  leg), too thin a slate to judge the plays; the comparison needs a 17:00 board.
- **The live app's Recommendations tab offered retiered lines until
  2026-10-15.** The phone push re-checks every leg against the current
  board (Shortlist.reject_moved_rows/2) but the tab ranked the raw pool
  unchecked, so a pool entry outlived its row for up to three hours: George
  Kittle Receptions 5.5 was the tab's top standard pick after PrizePicks
  last listed it standard at 20:25 and relisted 5.5 as a demon at 21:04.
  The tab's pool now goes through Shortlist.reject_moved_matches/2 on each
  refresh.
- **The 17:00 report played demon and goblin lines as standard until
  2026-10-15.** ParlayAPI lists one PrizePicks line under more than one
  tier: Shane Drohan's Hits Allowed 2.5 opened standard at 13:14, goblin at
  15:44 and demon at 16:44, and the standard copy stayed in the two-hour
  union, so that evening's #1 play had two legs (Drohan 2.5, Junior
  Caminero's H+R+RBI 1.5, demon from 15:34) that were not standard lines.
  Not only staleness: one 18:25 response listed Chet Holmgren Points 11.5 as
  standard and as goblin under two event ids for the same game, three
  minutes apart, and Gilgeous-Alexander's 3-PT 1.5 the other way round, so
  the feed's timestamps cannot pick the true tier. Both readers -- the
  report's `parlay_board.live_rows` and BoardLive.Board -- now drop a
  standard line also live under another tier (`NOT_TIER_CONFLICT_SQL`, one
  text held equal by a test): 92 of 4,149 standard lines at 18:25. Grading
  is unchanged, so the graded archive still holds those rows as standard;
  a tier-rate analysis should drop them the same way.
- **Two NBA stars were teamless on the ParlayAPI board until 2026-10-15.**
  The feed carries no team, so `parlay_board.team_lookup` fills one from
  board.db; the `NBA` players rows for Chet Holmgren and V. Wembanyama had
  none, though NBASZN and NBAP both did (OKC, SAS). 39 NBA rows went into
  the 17:00 report teamless ("Chet Holmgren (, NBA)"). A teamless player now
  takes the team every sibling league agrees on; a disagreement leaves the
  player teamless. It filled those 39 rows and nothing else: the remaining teamless
  single-player rows (CFB 20, NFL 70, NHL 17) have no sibling row at all.
- **Two in five NBA team-days had no closing-line game until 2026-10-15.**
  ParlayAPI's `basketball_nba` `/events` lists events that are not games (a
  four-minute grid of start times that slides between calls; never a box
  score or a prop), and each becomes a `games` row: 119 since 10-01. On a
  real game day the team "played" several times, so `snapshot_lines`'
  team-and-date lookup returned None. Replayed over 10-01 -> 10-15 on every
  game with a box score: NBA team-days resolved 67 of 106 before and 106
  after, once `game_for_team` prefers the one row another source names or a
  board row links to; CFB 463 -> 496 of 524, WNBA 84 -> 92, NHL 328 -> 330,
  MLB unchanged (its 4 doubleheaders still refuse) and no lookup that
  resolved before resolves to a different game now.
- **A quarter of CFB poller rows could not be graded until 2026-10-15.**
  The odds feed names a school several ways ("Wisconsin", "Oregon", "Miami
  Hurricanes") and each unmatched form became its own team, so one kickoff
  got two `games` rows and `identity.game_for_team` read it as a
  doubleheader and linked nothing: 2,337 of 9,293 CFB rows unlinked, 1,801
  of them for that reason. It now defers to the row whose both sides carry an
  ESPN team alias, which is the one settlement resolves to. One matchup at
  two kickoff times was the next case: Oregon-Nebraska moved from 16:00Z to
  03:00Z, ParlayAPI issued a new event id, the 11-hour gap is outside
  `GAME_MATCH_WINDOW_H`, and the old row never went away. Since 2026-10-15
  the poller passes each row's start time and `game_for_team` first keeps the
  games row within `START_MATCH_S` (30 min) of it -- the same one
  settlement's nearest-kickoff match picks; a dry run on the live board
  linked 492 of 1,970 unlinked poller rows (Oregon 228, Nebraska 146); the
  07:24 poll linked 494. **Linking is not grading, though:** the welds can
  leave one real game as rows sharing no team id at all (Missouri at Ole Miss
  is `tigers@miss` and `missouri_tigers@rebels`), and ESPN's box score lands
  on one. So `materialize_graded` now first moves a row whose game has no
  result for its player to the one same-league game within 30 minutes of its
  start that does (`outcomestore.relink_by_player`) -- which also grades rows
  that never linked (Baylor's abbreviation-only `cfb:bay` has no fixtures).
  Not yet measured: 10-17 is the poller's first CFB Saturday, and on 10-10
  only 45 of 166 CFB `games` rows got a box score. **Worse, and only half fixed:** word-suffix team
  matching, right for "Cubs" -> "Chicago Cubs", welded different schools in
  college. 45 CFB team ids held more than one school's abbreviation --
  `cfb:tigers` is Auburn, Clemson, LSU, Memphis and Missouri, `cfb:wildcats`
  six schools, and ESPN's own `bc` and `usm` both map to `cfb:eagles` -- and
  `cfb:kentucky` is named "Eastern Kentucky". A mascot-only "Tigers" matched
  whichever Tigers school arrived first. Since 2026-10-15 college leagues
  refuse a name match whose abbreviation disagrees with the candidate's
  (`identity._college_compatible`) or that differs by a leading directional,
  so no NEW welds form; the cost is a duplicate id where two sources use
  different abbreviations for one school (`ou`/`okla`), which the duplicate
  -games tie-break above absorbs. The existing 45 are still welded: poller
  rows on those teams link to nothing (most of the 1,106 CFB rows still
  unlinked) and need a reviewed split of the `teams`/`games` rows, which
  `run/merge_teams.py` cannot do -- it merges, never splits.
- **NHL shots on goal were all 0.0 until 2026-10-14** -- `shared/feeds/espn.py`
  read ESPN's `SOG` column, which is empty; `S` is the real one (it sums to
  each team's `shotsTotal`). Fixed and re-settled for 2026-09-18 -> 10-13:
  6,139 graded legs now hit standard 43% / goblin 66% / demon 22% on the over,
  instead of 0%. Any NHL rate computed before that date is wrong.
- **Do not build the optimizer without pricing flex first.**
  `tests/test_payout_reachability.py` fails the moment `research.optimize`
  is imported, deliberately: twelve unverified numbers would become live prices.
