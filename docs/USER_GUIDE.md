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

| time | job | what it does |
|---|---|---|
| 03:00 | compact events | gzips finished tick partitions (14.5x) |
| 04:00 | **backup** | verified copy of raw, events, database |
| 08:00 | coverage audit | studies mappings, commits its own changes |
| 09:00 | account batch | balances, entries, ledger |
| 10:00 | **sync games** | schedule → games. Nothing links before this |
| 10:20 | **settle outcomes** | box scores → what actually happened |
| 10:30 | **digest** | pushes the morning summary to your phone |
| 17:00 | daily scan | scrape the board, match against books, report |
| 17:10 | **snapshot lines** | book consensus. **Must be pre-game** |
| 18:30 | watchdog | alerts if anything has gone quiet |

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
python -m run.query --examples            # 11 canned analyses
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

### Browsing — Datasette

```powershell
python -m run.explore     # http://127.0.0.1:8790/board/graded_legs
```

Runs as a service (`algo - explore`). Point-and-click: facet by tier, league or
date, filter without writing SQL, export CSV, and permalink any query. All the
canned analyses above are there too, under **Queries**.

### Trends — Grafana

```powershell
python -m run.dashboards          # http://127.0.0.1:3000
```

Runs as a service (`algo - dashboards`). **`/health` shows you now; Grafana
shows you the shape.** Archive growth, freshness sawtooths, job-duration drift,
tier rates. This is where a number that quietly stopped moving becomes obvious.

### Reaching both from your phone

All three are published on one hostname, one certificate:

```
https://<your-box>.ts.net/           the UI
https://<your-box>.ts.net/explore    Datasette
https://<your-box>.ts.net/grafana    Grafana
```

Set up once each:

```powershell
python -m run.explore --setup-tailscale
python -m run.dashboards --setup-tailscale
```

The **Health** page links to both, using whatever hostname you reached it on.

---

## The pages

| page | what it's for |
|---|---|
| **Slip** | live monitoring of a slip you're building |
| **Recommendations** | tonight's candidates, with the archive's track record above them |
| **Performance** | deposits, withdrawals, entries |
| **Coverage** | PrizePicks leagues → ParlayAPI mapping |
| **Health** | is it running, working, growing |
| **Ops** | controls |

Plus **Datasette** on port 8790 for exploring the archive — a separate app, not
a page in this UI.

---

## When something's wrong

```powershell
python -m run.doctor              # 16 checks, each with its own fix line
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

### A job stopped running

```powershell
python -m run.query --example job_health
```

`LATE` means it hasn't run. Check Task Scheduler, and check the box isn't
sleeping (Power → sleep → **Never**).

### Rebuild everything from scratch

```powershell
python -m run.backfill      # rebuilds from data/raw
```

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
