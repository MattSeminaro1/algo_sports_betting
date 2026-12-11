# Algo Sports Betting

Three capabilities, one shared brain. Every one of them reduces to the same
question — *what is this actually worth, and what is the market charging?* —
so the probability machinery is shared and only the venue differs.

> **Start here: [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md)** — what to type,
> what the daily jobs do, how to read the digest, and what to do when
> something breaks.
>
> **[`docs/PIPELINE.md`](docs/PIPELINE.md)** — how a line becomes a
> graded result, why the jobs run in the order they do, and the two rules
> (*store the value not the verdict*; *resolve identity once, on write*) that
> everything else depends on. Read it before changing anything that writes to
> `board.db`.
>
> **[`docs/SCHEMA.md`](docs/SCHEMA.md)** — the tables and views in
> `data/board.db`, how they join, what each one answers, and how to connect
> DBeaver to it safely. Start here to explore the data. It covers all 17 views
> and 21 of the 30 tables; `paper_entries`, `push_comparisons`, `lineups`,
> `market_map`, `stat_map`, `alerts`, `correlations_by_tier`,
> `correlation_stability` and `correlation_replication` are in the database but
> not yet in the map.
>
> **[`docs/ANALYTICS.md`](docs/ANALYTICS.md)** — how to ask the archive
> questions, how to tell whether the machine is working, and why the alerting
> layer is switched off.
>
> **[`deploy/SETUP.md`](deploy/SETUP.md)** — standing up a new machine.

```powershell
python -m run.measure     # was any of this right?
python -m run.query --examples   # ask the archive something
python -m run.doctor      # is this install healthy?
python -m run.digest      # the morning summary
```

## Layout

**Two languages, one data lake.** Python owns everything that runs on a
schedule and everything that decides what a bet is worth. Elixir owns
everything that has to be live: the websocket feeds, in-memory matching, and
the only UI. They meet mostly on disk, at two files:

| File | Written by | Read by |
|---|---|---|
| `data/board.db` | Python (`run.poll_board` every 10 min, scrape, account batch, paper trading) **and** Elixir (Relay) | both |
| `data/events/date=*/venue=*/` | Elixir (`BoardLive.Archive`) | Python (freshness checks, queries) |

**Python does call Elixir, and two scheduled jobs depend on it.** What the
live recommender would push right now is computed from an in-memory board that
is never written to disk, so the only way to ask is to run it. Two ways out:

- `mix board_live.shortlist_preview` in `phx/board_live/` -- runs the CURRENT
  tree against `board.db`. Used by `run/paper.py --auto` (`algo - paper auto`,
  hourly) and by `run/compare_push.py`'s default offline path.
- `board_live.bat rpc` against the running prod release -- asks what is
  actually DEPLOYED, which on this box can be several commits behind. That is
  `run/compare_push.py --live`, i.e. the 17:20 `algo - push compare` job.

The call goes one way only: Elixir never invokes Python. Neither path is
load-bearing for the live app -- if the Elixir tree is unbuilt, `paper --auto`
records a `"why"` and `compare_push` exits -- but both are load-bearing for
knowing whether the two recommenders agree.

That split is historical but has held up: the scrape needs a headed Chrome and
a residential IP, and the settlement/grading maths is years of Python. The
live half needs thousands of messages a second and supervised sockets, which
is what the BEAM is for.

```
shared/            <- USED BY EVERYTHING PYTHON. Never imports its siblings.
  config.py          API keys (ParlayAPI, Odds API), config.local.json
  db.py              one SQLite file (data/board.db), one connection per thread
  devig.py           American odds <-> probability, vig removal
  names.py           player-name normalization + fuzzy matching
  identity.py        stable ids for teams/games/players -- REFUSES to guess
  boardstore.py      the PrizePicks board, carrying identity ids
  linestore.py       closing book lines, frozen at first pitch
  outcomestore.py    what actually happened: the VALUE, never a verdict
  eventlog.py        the data lake's reader: partitions, freshness, replay
  metrics.py         hourly time series (archive growth, board coverage)
  notify.py          ntfy push, with signed one-tap command buttons
  alertstate.py      alert dedup: cooldown, escalation, "it's over" messages
  runlog.py          every job run, so a job that stops is visible
  pplinestore.py     pp_line_history: every PrizePicks line opened, moved, pulled, returned
  accountstore.py    balances, entries, transactions (the Performance data)

run/               <- the jobs. See docs/PIPELINE.md for the ORDER.
  sync_games.py      games, from three sources: MLB StatsAPI (MLB only, and
                     nothing else may create an MLB game), ParlayAPI /events
                     for upcoming fixtures in every other league, ESPN for
                     games already played
  snapshot_lines.py  retains the book consensus BEFORE first pitch
  settle_outcomes.py final MLB box scores -> outcomes
  settle_espn.py     the same for NFL / CFB / NBA / WNBA / NHL
  backfill.py        replays data/raw so yesterday's props can still be
                     graded -- the live board is pruned before settlement
  watchdog.py        daily: notices when any of the above goes quiet
  pulse.py           every 5 min: is the live feed producing, is the board
                     poller still finishing (poller_stale after 45 min), and
                     did the daily watchdog run (watchdog_missed after 30 h)?
  digest.py          the morning push: what the archive learned
  doctor.py          is this install capable of running at all?
  sample_metrics.py  hourly sampler feeding Grafana
  compact_events.py  gzips finished event-log partitions and aged data/raw snapshots
  backup.py          verified copy of raw payloads, event log, database
  agent_daemon.py    acts on the signed buttons the alerts carry
  coverage_audit.py  studies ParlayAPI markets against the board, maps what it can
  poll_board.py      every 10 min: PrizePicks board off ParlayAPI -> board.db +
                     pp_line_history, match -> matched_latest, -> closing_lines

batch_pickem/      <- CAPABILITY 1: PrizePicks pick'em batches
  daily.py           the 5PM report (entry point: python -m batch_pickem.daily)
  scrape.py          headed-Chrome board scraper (DataDome needs a real window)
  parlay_board.py    the same board off ParlayAPI's prizepicks book -- the
                     board's source since DataDome blocked this IP on
                     2026-10-13. Writes board.db (source 'parlayapi') and
                     board_latest; no wager_sides or flash lines
  match.py           joins PrizePicks board <-> book props, devigs
  line_shift.py      P(over) at a PrizePicks line the books did not quote:
                     bracket / normal / negative binomial, guards, backtest, calibration
  payouts.py         multiplier tables, measured off real placed entries
  settle_board.py    grades placed legs against Kalshi settlement

prediction/        <- CAPABILITY 2 + 3: prediction markets, and the extension
  kalshi.py          Kalshi price client (public API, bots allowed)
  pp_account.py      the account batch: balances, entries, ledger
  pickem_extension/  Chrome extension: captures the live PrizePicks board
                     into BoardLive.Relay (ws://127.0.0.1:8788)

phx/board_live/    <- the live half, and the only UI (Elixir/Phoenix LiveView)
  streaming/         ParlaySocket: one supervised websocket per sport
  matching/          Board (in-memory index), Matcher, Devig, MarketMap
  relay/             receives the Chrome extension's frames; writes board.db
  lake/              Archive (writes the data lake), Compactor, Monitor, Purge
  recommendations/   Correlation, ParlayBuilder, Shortlist (the phone push)
  analytics/         the Performance tab: money in, money out, reconciliation
  health.ex          /api/health -- per-socket frame ages, board age
  notify.ex          ntfy push from Elixir (the shortlist)

research/          <- analysis nothing scheduled runs: perfstats, behavior,
                      fairvalue, correlation, the unwired optimizer. Kept out
                      of batch_pickem/ so the scheduled path stays small.

tests/             <- the Python suite (pytest). The Elixir suite is separate:
                      `mix test` from phx/board_live/.
```

The Python dependency runs one way only: `batch_pickem/ -> shared/ <- prediction/`.
Nothing in `shared/` may import from either sibling.

## How it actually runs

Nothing here is started by hand. Two mechanisms, and the difference matters:

* **`phx/board_live` is a Windows service** (`deploy/board_live_service.ps1`,
  elevated), registered through **erlsrv** -- Erlang's own service wrapper --
  from a `MIX_ENV=prod` release. It starts at boot with nobody logged in.
  This is the one piece that does not need a desktop session, because it
  drives no browser. **It redeploys itself:** `run.pulse` runs
  `python -m run.deploy` once a commit to `phx/board_live` has been quiet 30
  minutes, through the elevated on-demand task `algo - deploy board_live`
  (`deploy/register_deploy_task.ps1`, run once, elevated) -- and only for
  committed code whose `mix test` and prod compile pass.
* **Everything Python is a scheduled task** (`install_tasks.ps1`), running
  `-LogonType Interactive` on purpose: the scrape drives a headed Chrome to
  clear DataDome, and a headless-looking visit poisons the browser profile.
  The trade is that those start at LOGON, not at boot.

**Four layers watch the live feed, each blind to the next:**

1. `BoardLive.Supervisor` restarts a crashed child -- but dies with its VM.
2. The Windows service restarts a dead VM -- but cannot see one that is alive
   and producing nothing.
3. `run/pulse.py` polls `/api/health` every 5 minutes and catches exactly
   that -- but runs on this box, so it dies with it. Since 2026-10-15 it also
   raises `poller_stale` when `run.poll_board` -- the board's only source while
   DataDome blocks the scrape -- has not finished OK in 45 minutes; the daily
   board check waits 26 hours, which was sized for a once-a-day scrape. And it
   raises `watchdog_missed` when the daily watchdog has not started in 30
   hours: on 2026-10-14 a reboot made every daily task skip (they run only
   while the user is logged in, and are not caught up at logon) and nothing
   alerted, because the one job that checks for missed jobs was one of them.
4. `BoardLive.Health` pings an external dead man's switch every 60s, which
   alerts when the pings **stop**. The only signal that survives losing power.

Layer 4 is off until `DEADMAN_URL` is set in the User environment and the
service is reinstalled; `/api/health` reports `deadman_configured` so an
unarmed switch cannot be mistaken for a quiet one. The running app's **Docs
tab** carries the full reasoning for all four, and is the canonical place for
it -- it is kept in step with the code by a test.

## Capability 1 pipeline

**scrape PrizePicks board** → **match lines to sharp sportsbook props → devig** →
score legs → optimize full entries (correlation-aware).

Current status:
- Stage 1 (scraper) — **working**
- Stage 2 (sportsbook matcher + devig) — **live on ParlayAPI**
- Stage 3 (entry optimizer) — **working, offline-validated**
- Stage 4 (demon/goblin distribution model) — **model + playing-time adjustment
  built and validated (bias eliminated). Prices the whole board accurately, but
  cannot yet produce demon/goblin BETS: that needs PrizePicks' demon/goblin
  payout + direction mechanics, which are not modeled (see below).**

## Stage 2: sportsbook matcher

Attaches each PrizePicks line a **no-vig consensus probability** from sharp
sportsbooks — the sharp signal the entry optimizer turns into EV. Modules:

- `shared/devig.py` — American-odds math + vig removal (multiplicative / additive / power)
- `shared/feeds/parlayapi.py` — **the live source.** Player props across books,
  and the same feed `phx/board_live` streams over a websocket
- `shared/feeds/oddsapi.py` — The Odds API v4 client. **Fallback only**, reached
  solely via `--odds-api`, kept for the day ParlayAPI is down
- `batch_pickem/league_markets.py` — PrizePicks stat → book market map for
  **every** league (`LEAGUES`), and the file the coverage audit rewrites. It
  imports `batch_pickem/mlb_markets.py`, which is only the MLB table
- `shared/names.py` — player-name normalization + fuzzy match across sources
- `batch_pickem/match.py` — joins board ↔ book props, devigs at the matched line

Each module self-tests offline:
```powershell
.\.venv\Scripts\python -m shared.devig
.\.venv\Scripts\python -m shared.names
```

### Running the matcher

The live source is **ParlayAPI**, on a business plan with **1,000,000 credits a
month** — roughly 24 per full run, so the budget is not a constraint on how
often anything runs. Earlier versions of this file treated a 1,000/month free
tier as a hard ceiling and told you to ration runs; ignore that, it is gone.

`config.local.json` (gitignored) holds `parlay_api_key`. To run the matcher --
first scrape the board so `data/board_latest.jsonl` exists:
   ```powershell
   .\.venv\Scripts\python -m batch_pickem.scrape --leagues MLB
   .\.venv\Scripts\python -m batch_pickem.match
   ```
   Output: `data/matched_latest.jsonl` — one row per matched prop with
   `fair_prob_over/under`, `book_line`, `line_match`, `n_books`, and the
   PrizePicks `tier`/`is_discounted` flags. Where the books did not quote the
   PrizePicks line, `shift_prob_over` / `shift_method` / `shift_guard` carry
   `batch_pickem/line_shift.py`'s estimate AT the PrizePicks line;
   `fair_prob_over` still means "at `book_line`".

**Quota note:** each event's props cost quota = (#markets) × (#regions). With
~13 MLB markets that's ~13 units per game; the client prints remaining quota so
you can watch it. Limit games with `run(limit_events=N)` while testing.

## Stage 3: entry optimizer

Turns matched props into the **exact slip(s) to place** — legs, entry type,
and stake — not orphaned "good legs." Modules:

- `batch_pickem/payouts.py` — PrizePicks Power/Flex multiplier tables. **Verify these
  against your own account** (they vary by region/promo); they drive every EV.
- `research/ev.py` — entry EV via exact Poisson-binomial hit distribution, plus
  fractional-Kelly stake sizing (numeric, handles Flex's multi-outcome payoff).
- `research/optimize.py` — searches legal leg combinations (distinct players,
  2+ teams), values each, ranks by EV, returns diversified slips or "NO PLAY".

Each self-tests offline:
```powershell
.\.venv\Scripts\python -m batch_pickem.payouts   # (no output = imports clean)
.\.venv\Scripts\python -m research.ev
```

Run it (after a live matcher run has produced `data/matched_latest.jsonl`):
```powershell
.\.venv\Scripts\python -m research.optimize
```
Output: ranked entries with EV, win probability, and a **quarter-Kelly stake %
of bankroll**, saved to `data/recommendations_latest.jsonl`. You place manually.

### v1 limitations (deliberate, documented)

- **Standard tier only.** Demon/goblin lines differ from every book line, so
  their true probability needs a full stat *distribution*, not a single
  devigged book number. Including them now would fabricate EV. (Next refinement.)
- **Independence assumption.** EV assumes legs are independent. Same-team stacks
  are *flagged* (`corr_flag`) because real positive correlation makes their true
  EV higher than shown — a correlation model (needs historical data) is the
  other major next step.
- **Ranking is by EV.** A high-EV 6-leg longshot can rank above a steadier play;
  weight the **stake %** column, which already shrinks high-variance entries.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\playwright install chromium   # Chrome must also be installed
```

## Usage

```powershell
.\.venv\Scripts\python -m batch_pickem.scrape                # full board
.\.venv\Scripts\python -m batch_pickem.scrape --leagues NBA MLB
```

Output:
- `data/raw/pp_board_<timestamp>.json` — raw API snapshots (keep for backtesting)
- `data/board_latest.csv` / `.jsonl` — normalized rows: player, stat, line,
  tier (standard/demon/goblin), promo/discount flags

## Stage 4: distribution model + playing-time adjustment

Prices the 90% of the board (demon/goblin) that no sportsbook quotes, using the
free MLB Stats API — no key. Modules:

- `batch_pickem/mlb_stats.py` — player directory + per-game stat series (cached).
- `batch_pickem/distribution.py` — negbin/Poisson fit → P(over/under any line), plus
  `adjusted_line_probability` (playing-time-scaled).
- `batch_pickem/lineups.py` — today's confirmed lineups (batting slot → expected PAs)
  and probable pitchers.
- `batch_pickem/price_tiers.py` — prices every confirmed prop, all tiers, with a
  book cross-check where a sportsbook priced the same line.

Run: `python -m batch_pickem.price_tiers` → `data/priced_legs_latest.jsonl`.

**Validated:** against the sharp book on 55 confirmed-lineup hitters, the
playing-time adjustment cut signed bias from −3.1% to **+0.4%** (eliminated) and
mean abs error to ~4% (matchup noise). The model now agrees with sharp books
where both exist — which is exactly why it finds **no** standard-tier edge
(PrizePicks standard lines *are* the market).

**Two walls before demon/goblin BETS are possible:**
1. **Payout + direction mechanics unmodeled.** Demon/goblin are directional,
   boosted/reduced-payout lines. Naively picking the higher-probability side
   yields nonsense (trivially-true unders like "under 0.5 triples @ 99%"). We
   need PrizePicks' current demon/goblin payout structure and offered direction
   — verify against a live account (the 1.05/1.0/0.95 tier weights suggest a
   points-based flex, which would also change Stage 3's payout tables).
2. **Model-only "edges" are suspect.** A model-only standard leg reading 66%
   is more likely model overreach than a soft line, precisely because standard
   lines are sharp. Trust `book_confirmed` legs; treat `model_only` as a
   research signal, not a bet.

## League coverage (auto-activating)

Section 1 (vs sharps) covers every league in `league_markets.LEAGUES`, which
is seven: MLB, WNBA, WORLD CUP (Over-only markets use a flagged vig-haircut
estimate, not a true devig), NFL, NBA, NHL and CFB. A league is configured
before its season and activates automatically when board rows and upcoming
events appear, so the list does not change when a season starts.
Only games within 36h are probed (books don't post props earlier).

Section 2 (fair-line correlation) runs one provider per sport
(`corr_providers.PROVIDERS`): MLB (game logs + lineups), WNBA
(stats.wnba.com), TENNIS (Sackmann CSVs, pooled opponent lifts), Dota2
(OpenDota per-map kills, line/2 approximation), LoL (Leaguepedia cargo API,
2.5s pacing + 30s rate-limit backoff; Bo3 lines at line/2.4), and CS2 (stub:
no free per-map kills source exists -- HLTV blocks scraping, bo3.gg's API
lacks player game stats; reports its own unavailability). Providers fail
soft; adding a sport = one class implementing `top_pairs()`.

**Key measured fact:** Dota2 same-team kills lifts run 1.44–1.73x — the only
sport found ABOVE the 1.33x threshold where correlation alone beats standard
multipliers on fairly-priced lines.

**Football stacks, by role** (`python -m shared.correlations --football`,
FINDINGS §4): a QB with his own receiver lifts 1.12–1.17 in NFL and CFB, both
directions, replicating across halves; a QB with his own running back is
*below* independence (~0.93). Measured, not yet priced into any entry; the
out-of-sample record on later games is `python -m shared.correlations
--football --forward`.

## Daily job

`python -m batch_pickem.daily` (add `--no-scrape` to reuse existing data) produces a
four-section report saved to `data/reports/daily_<date>.txt`. Each section
runs isolated (`daily._section`): one that raises is named at the top of the
report (`!! SECTION ... FAILED`) and counted as `sections_failed` on the
`daily` run, and the rest of the report is still written and pushed.

It prices against three books (`match.DAILY_BOOKS`: bet365, draftkings,
fanatics). `--more-books` adds the eight other sportsbooks the live app
streams (`match.EXTRA_DAILY_BOOKS`: fanduel, caesars, pinnacle, parx, novig,
betmgm, betrivers, fliff) for about 120 more credits a run. It is off by
default in `batch_pickem.daily`, and **the scheduled 17:00 run passes it**
(`run_daily.cmd`, since 2026-10-20), so the report's plays are priced off
eleven books. Measured 2026-10-15 at 23:00 on one board: 880 exact-line
standard props instead of 364, 556 of them priced by two or more books instead
of 77, and NHL and WNBA priced at all; see docs/FINDINGS.md.

1. **Edges + correlation rundown** — same-game pairs, team stacks, cross-game
   mispricing with EV and breakeven multipliers (compare vs app display).
2. **Fair-line correlation picks** — props with no sharp reference, legs assumed
   50%; ranked purely by measured same-team lift. +EV at 3x needs lift > 1.33.
3. **Promo/goblin lineups** — flash-sale lines built into highest-EV entries.
   Goblin hit probabilities are implied from observed payout ratios
   (2-pick w/ goblin = 2x ⇒ p≈0.75; 3-pick w/ one goblin = 3.5x ⇒ p≈0.714).
4. **Line-shift watchlist** — standard legs at a PrizePicks line the books did
   not quote, priced by `batch_pickem/line_shift.py` and shown at ≥55%. **Not
   plays**: they are being graded (`python -m batch_pickem.line_shift
   --calibration`) and enter section 1 only if `line_shift_legs: true` is set
   by hand. The first backtest (2026-10-14) ran 4-5 points overconfident;
   since counts moved from a Poisson to a negative binomial with fitted
   dispersion (2026-10-15) it is close to calibrated on 2,765 mismatched lines
   over 120 games: predicted 0.63 / 0.71 / 0.80 hit 0.63 / 0.69 / 0.81, Brier
   0.1936 vs 0.2670 for the unshifted book price. Most of those lines are
   goblin/demon rungs, and the normal (yardage) method's guarded sample is
   still thin, so the forward record decides.

## Remote access over Tailscale — **working, over HTTPS**

The only UI is **phx/board_live** (Elixir/Phoenix LiveView), reachable from the
phone anywhere at <https://mattspc.tail16be59.ts.net>. `tailscale serve`
terminates TLS on the tailnet and proxies to `127.0.0.1:4000`; the app binds
loopback only, so the LAN cannot reach the port at all.

Current full mapping (`tailscale serve status`):

```
https://mattspc.tail16be59.ts.net           (tailnet only)
|-- /        proxy http://127.0.0.1:4000    phx/board_live (Elixir/Phoenix)
|-- /grafana proxy http://127.0.0.1:3000    Grafana dashboards
```

A tab opens directly with `/?tab=<name>` (`coverage`, `performance`,
`control`, ...), which is what phone notifications link to (`notify.ui_url`,
from `ui_base_url` in config.local.json).

This is `serve` (tailnet only), not `funnel`: the certificate is public, the
site is not. The tailnet is the boundary; the app has no login of its own.

The app runs as the Windows service `board_live_board_live`, installed by
`deploy/board_live_service.ps1` (not `install_tasks.ps1`), so it comes up
with the machine. The Python pick'em UI (`prediction/pickem_ui.py`, port 8789)
was retired 2026-09-16.

## Why the scraper opens a Chrome window

PrizePicks' projections API is behind DataDome bot protection. Findings from
testing (July 2026):

- Plain HTTP and TLS-impersonated clients (curl_cffi): **403**.
- Headless browsers (any flavor, even with valid cookies): **captcha**.
- The DataDome cookie is bound to the browser's TLS fingerprint — it cannot
  be replayed from a lightweight HTTP client.
- A **headed real Chrome** with `--disable-blink-features=AutomationControlled`
  and `--enable-automation` removed passes the interstitial automatically.
- Trust lives in `.browser_profile/`. **Never open the trusted profile in
  headless mode** — a captcha'd visit poisons the profile and headed runs
  start getting captchas too. If that happens: delete `.browser_profile/`
  and run again (fresh identity re-earns trust).

No PrizePicks account or login is used anywhere; the board is public.

**When DataDome blocks the network rather than the browser** — the page reads
"Access is temporarily restricted" and names this box's IP, as it did from
2026-10-13 — no profile change gets through, and retrying only extends it.
Set `"board_source": "parlayapi"` in `config.local.json` and
`batch_pickem.daily` reads the board from ParlayAPI instead
(`batch_pickem/parlay_board.py`), contacting PrizePicks not at all. What that
board lacks is listed in the module's docstring.

**Since 2026-10-14 that is the normal path, not a fallback.** `algo - poll
board` (`run/poll_board.py`) pulls the board every 10 minutes into `board.db`
as source `parlayapi` -- which brings the live app back, since
`BoardLive.Board` reloads it every 5 minutes -- records every line opened,
moved and pulled in `pp_line_history`, re-matches against the books (falling
back to whichever books quote a league when bet365 / DraftKings / Fanatics do
not -- that is what prices NHL and WNBA at all) and refreshes `closing_lines`. ParlayAPI's PrizePicks feed is a rolling partial
view (each pull misses 15-25% of lines, rotating), so a line counts as pulled
only after 2 hours unseen (the collector refreshes parts of the feed roughly
hourly) and every consumer reads the union. The 9AM
account batch is disabled while the block stands -- it is the one job that
still opens PrizePicks.

## Notes

- Scraping violates PrizePicks ToS. No automation touches any user account.
- Keep polling polite (the scraper sleeps between league fetches).
