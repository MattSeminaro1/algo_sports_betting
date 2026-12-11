# User guide

Everything you actually do with this system, in the order you'd do it.

The other docs explain *why*: [`PIPELINE.md`](PIPELINE.md) for how a line
becomes a graded result, [`ANALYTICS.md`](ANALYTICS.md) for the query and
observability layers, [`../deploy/SETUP.md`](../deploy/SETUP.md) for standing
up a machine. This one is *what to type*.

**[`FINDINGS.md`](FINDINGS.md) is what the archive has actually established** —
which tiers are worth betting and which are a trap, what the payout table gets
wrong, and what is not yet measurable. Read it before acting on any number
this system prints, and before re-investigating something it already answers.

---

## The 30-second version

```powershell
python -m run.doctor      # is everything healthy?
python -m run.digest      # what happened, what's wrong
python -m run.measure     # what does the archive say?
```

If all three look fine, there's nothing to do. The system runs itself.

---

## Every day (automatic — you don't run these)

Twenty-four registered tasks. `run/doctor.py`'s `EXPECTED_TASKS` is the list of
record and `tests/test_doctor.py` holds it equal to `install_tasks.ps1`, so if
this table and that list ever disagree, the list is right.

| time | job | what it does |
|---|---|---|
| every 5 min | pulse | live-feed check, board-poller check (`poller_stale` after 45 min), daily-watchdog check (`watchdog_missed` after 30 h), the dead man's switch ping, and auto-deploy of `phx/board_live` once a commit is 30 min quiet (`run.deploy`; tests first, result pushed) |
| every 10 min | **poll board** | PrizePicks board off ParlayAPI → `board.db` + `pp_line_history`, match → `matched_latest.jsonl` (fallback books price NHL and WNBA), → `closing_lines` |
| hourly | sample metrics | the time series Grafana draws |
| hourly from 09:00 | paper auto | the simulated bettor: records any +EV entry the live board offers |
| 03:00 | compact events | gzips finished tick partitions (14.5x) and aged `data/raw` board snapshots (27x) |
| 04:00 | **backup** | verified copy of raw, events, database |
| 06:00 Sundays | agent writer | keeps documentation honest about the code (weekly) |
| 06:30 | agent streaming | gets board rows matched to something that can price them |
| 07:00 | agent sre | daily sweep for failing jobs; also dispatched by the watchdog |
| 08:00 | coverage audit | studies mappings, commits its own changes |
| 09:00 | account batch | balances, entries, ledger. **Disabled since 2026-10-14** (DataDome block) |
| 10:00 | **sync games** | MLB StatsAPI + ParlayAPI + ESPN → games. Nothing links before this |
| 10:05 | analyst | read-only agent: what looks wrong in the archive, into the digest |
| 10:20 | **settle outcomes** | MLB box scores → what actually happened |
| 10:30 | **digest** | pushes the morning summary to your phone |
| 10:35 | **settle espn** | the same for NFL / CFB / NBA / WNBA / NHL |
| 10:50 | **backfill graded** | replays `data/raw` so yesterday's props can still be graded |
| 11:00, every 30 min | sync lineups | confirmed MLB batting orders and probable pitchers |
| 11:05 | paper settle | grades yesterday's paper entries against what happened |
| 11:15 | agent pm | ranks the backlog from the team's reports |
| 17:10 | **snapshot lines** | book consensus. **Must be pre-game** |
| 17:20 | push compare | diffs what batch_pickem recommended against what the live app would push |
| 17:25 | paper record | records what the report recommended, before the games are played |
| 18:30 | watchdog | alerts if anything has gone quiet, and if the live app's build is over 6 h behind commits to `phx/board_live` (`deploy_stale`: auto-deploy is stuck; `deploy_unregistered`: run `deploy/register_deploy_task.ps1` once, elevated). ParlayAPI timeouts, 5xx and empty polls are reported once as `upstream_failing` and do not count toward `job_failing` or send the SRE agent |

**A ParlayAPI outage is one alert.** After three board polls in a row fail on
ParlayAPI's side, the 5-minute pulse sends `parlayapi_down` ("ParlayAPI failing
for N min"), repeated every 2 hours while it lasts, and folds the live-feed and
board-poller alerts into it. There is nothing to fix locally; it clears on the
next good poll. If the live app goes silent while the polls still succeed, that
is a local fault and still alerts as `live_feed_stalled`.

The 17:00 board scan is scheduled too, as `PrizePicks Daily 5PM CT`, but it was
registered before `install_tasks.ps1` existed and that script leaves it alone —
so it is not in `EXPECTED_TASKS` and `doctor` does not check it.

`backfill graded` looks like a recovery tool and is not one: the live `board`
table is pruned past ~36h, so without it the archive records a few hundred legs
a day instead of several thousand. (Poller rows are the exception: backfill
cannot replay them, so the prune keeps them up to 7 days until graded.)

The order matters and is not stylistic — see `PIPELINE.md`.

**You'll notice it working** when the 10:30 digest lands on your phone. It
leads with whatever is wrong, or says "all green".

---

## Reading the digest

```
algo Sep 04: board is STALE (32.0h old)     <- the headline IS the problem

!! board is STALE (32.0h old)

ARCHIVE  31,521 graded legs
  standard   49.7% over  n=1,478 (vs 50%)
  goblin     65.9% over  n=5,365 (vs 73%)
  demon      19.4% over  n=24,678

JOBS (14d)
  settle_outcomes   ok      1x  last 0h  p50 0.3s
  ...

ALERTS   off; 0 rule(s) backtest as ready
```

If the title says a number and "all green", you can stop reading. If it names a
problem, that problem is the first line of the body too.

---

## Asking the archive questions

### From a terminal

```powershell
python -m run.query --examples            # 14 canned analyses
python -m run.query --example tier_rates  # run one
python -m run.query --list                # every view and table
python -m run.query "SELECT ..."          # anything
python -m run.query "..." --csv > out.csv
```

**Query the views, not the raw tables.** `v_graded_legs` has the lookahead
guard built in; a hand-written `board JOIN outcomes` silently includes lines
priced *during* the game and inflates every number you compute.

Most useful views:

| view | question it answers |
|---|---|
| `v_graded_legs` | did this line hit? **Start here** |
| `v_closing_lines` | what did the books say, and were they right? |
| `v_coverage_by_date` | how much did we collect each night? |
| `v_job_health` | is the machine working? |

### Tick history

```powershell
python -m run.query --events "SELECT venue, COUNT(*) FROM events GROUP BY 1"
```

Separate from the database on purpose — it's gigabytes of ticks, not megabytes
of state.

### Trends — Grafana

```powershell
python -m run.dashboards          # http://127.0.0.1:3000
```

Runs as a service (`algo - dashboards`). **The Control tab and `run.doctor` show
you now; Grafana shows you the shape.** Archive growth, freshness sawtooths, job-duration drift,
tier rates. This is where a number that quietly stopped moving becomes obvious.

### Reaching it from your phone

Both are published on one hostname, one certificate:

```
https://<your-box>.ts.net/           the UI (phx/board_live)
https://<your-box>.ts.net/grafana    Grafana
```

Set up once:

```powershell
python -m run.dashboards --setup-tailscale
```

---

## The line-shift watchlist (report section 4)

Standard legs where PrizePicks posted a line the books did not quote — the
only standard legs where PrizePicks can disagree with the market at all.
`batch_pickem/line_shift.py` estimates P(over) at the PrizePicks line; the
watchlist shows the ones at 55%+ that passed every guard.

**They are not plays.** The backtest ran 4-5 points overconfident at first;
since counts switched to a negative binomial (2026-10-15) it is close to
calibrated, but mostly on goblin/demon lines rather than the standard ones
listed here. Every one is frozen into `closing_lines` before
its game and graded afterwards:

```powershell
python -m batch_pickem.line_shift --calibration   # forward record: did 58% hit 58%?
python -m batch_pickem.line_shift --backtest      # the same question on history
```

When the forward record holds up over enough **games** (not legs), you can let
them into section 1 by adding `"line_shift_legs": true` to `config.local.json`.
Nothing turns that on automatically, and nothing should.

---

## The tabs

One page, phx/board_live. `/?tab=<name>` opens a tab directly.

| tab | what it's for |
|---|---|
| **Live Board** / **Matched Props** | the live ParlayAPI feed, and each quote joined to a board line |
| **Recommendations** | tonight's candidates and possible parlays |
| **Performance** | profit, ROI, deposits, withdrawals, entries |
| **Coverage** | which markets the live matcher knows, by league |
| **Control** | per-sport streaming, the data lake, the extension relay |
| **History** | the archived matched feed |
| **Docs** | how it fits together |

The Python UI's Slip Monitor (live pricing of the slip you were building) was
retired with it on 2026-09-16 and has no replacement; slips are still captured
to `data/pickem_slips/`.

---

## When something's wrong

```powershell
python -m run.doctor              # 22 checks, each with its own fix line
python -m run.watchdog --dry-run  # what's gone quiet
python -m run.query --example failures
python -m run.query --example orphans   # jobs killed mid-run
```

**`doctor` is the first thing to run, always.** `FAIL` blocks the pipeline;
`WARN` means degraded. Every failure prints what to do about it.

### The board went stale

Means the scrape failed and the report is running on yesterday's lines. It
self-heals at the next 17:00 run — the scraper now retries a DataDome 403
behind a fresh warm-up. If it persists two days:

```powershell
python -m batch_pickem.scrape --league MLB     # watch the Chrome window
```

If you see a login page, the browser profile lost its session — sign in by hand
in that window, close it, re-run.

**If the window says "Access is temporarily restricted"** ("unusual activity
from your device or network", naming your IP), that is a DataDome block on
the network, not a captcha, and every retry extends it. Stop scraping and
switch the board to ParlayAPI's copy of it, which sends nothing to PrizePicks:

```json
"board_source": "parlayapi"
```

(a key in `config.local.json`).

The 5PM job then runs `python -m batch_pickem.parlay_board` instead of the
scrape. It covers the standard tier fully but has **no over-only/both-sides
flag and no flash lines**. Set 2026-10-14, and since then the board has also
been polled every 10 minutes by `algo - poll board` (below), which keeps
`board.db` -- and so the live app -- current without the scrape at all.

`algo - account batch` is **disabled** while the block stands, because it
opens PrizePicks with the same browser profile. `Enable-ScheduledTask -TaskName
"algo - account batch"` once a normal browser loads app.prizepicks.com again.
**Re-running `install_tasks.ps1` re-enables it**, since registration recreates
every task.

### A job stopped running

```powershell
python -m run.query --example job_health
```

`LATE` means it hasn't run. Check Task Scheduler, and check the box isn't
sleeping (Power → sleep → **Never**).

### Rebuild everything from scratch

```powershell
python -m run.backfill --all-leagues     # rebuilds from data/raw
```

Without `--all-leagues` it replays MLB only (`--league` defaults to `MLB`).

Safe to re-run. This is why `data/raw` is the most protected thing in the
backup — the database is derived, the payloads are not.

---

## Backups

Set this once:

```json
"backup_path": "D:\\algo_backups"
```

Then it runs at 04:00 nightly, verified. To check or run manually:

```powershell
python -m run.backup                    # uses the configured path
python -m run.backup --list D:\algo_backups
python -m run.backup --verify D:\algo_backups\2026-09-04
```

**Right now this is unconfigured and `doctor` warns about it.** The archive
exists in one place.

---

## Alerts (currently off, on purpose)

```powershell
python -m run.alerts           # what WOULD fire. Safe, sends nothing
python -m run.alerts --check   # is any rule good enough to turn on?
```

A rule that says "place this bet" has to prove itself against the archive
first. Today:

```
edge_leg: would have fired on 1 legs across 1 game(s)
those legs hit 0.0%; a 3-pick needs 55.03%
NOT READY: needs 400 legs across 30 games
```

**Re-run `--check` every few weeks.** As the archive grows it will eventually
either say a rule is ready, or show you that it never becomes ready — both are
useful answers.

To enable, only once `--check` says so:

```json
"alerts_enabled": true,
"alert_edge_prob": 0.58
```

---

## Moving to the new box (Sept 10)

Full runbook: [`../deploy/SETUP.md`](../deploy/SETUP.md). The short version:

```powershell
# on the laptop
.\deploy\migrate.ps1 -Export -To E:\

# on the new box, after installing Git/Python/Chrome and cloning
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.lock.txt
.\.venv\Scripts\python -m playwright install chromium
.\deploy\migrate.ps1 -Import -To E:\
.\.venv\Scripts\python -m run.doctor
.\install_tasks.ps1
```

Two things that bite:

- Use **`requirements.lock.txt`**, not `requirements.txt`. Playwright's version
  is part of the browser fingerprint DataDome judges.
- Confirm **Windows Pro**. Home can't host Remote Desktop, which is how you'll
  reach a box in a closet.

Don't run both machines against the account at once.

---

## What the numbers currently say

```
standard   49.7% over   n= 1,478   (a coin flip, to within 0.2 sigma)
goblin     65.9% over   n= 5,365   (12 sigma below what the payout implies)
demon      19.4% over   n=24,678   (multiplier isn't in the feed)

2-pick standard    breakeven 4.04x   pays 3.0x   -25.8%
3-pick standard    breakeven 8.13x   pays 6.0x   -26.2%
3-pick + 1 goblin  breakeven 6.13x   pays 3.5x   -42.9%
```

Every entry shape currently loses. That's not a bug in the system — it's the
system working. The point of the archive is to find where that's *wrong*, and
six slates isn't enough to know yet.

**A leg needs 55.03%** for a 3-pick to break even, not 50%. Three coin flips at
6x return 0.75.

---

## Things worth knowing

- **No password exists anywhere in this project.** The scraper reuses a Chrome
  profile you signed into once. Never put your PrizePicks password in a config
  file.
- **`data/raw` is the most irreplaceable thing here.** Each file is a scrape of
  a board that no longer exists. The database is derived from it.
- **Demon and goblin EV is not computable** — PrizePicks doesn't publish their
  multipliers, and `adjusted_odds` in the feed is just a boolean flag.
- **Sample size is counted in games, not legs.** Nine hitters in one low-scoring
  game miss together.
