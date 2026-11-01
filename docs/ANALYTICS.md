# The analytics and observability layer

Three questions, three tools:

| question | tool |
|---|---|
| *what does the data say?* | `run.query`, `run.measure` |
| *is the machine working?* | `run.doctor`, `run.digest`, the Control tab |
| *should I act on something?* | `run.alerts` — **off**, and refusing to turn itself on |

---

## What the data says

### `python -m run.query`

A read-only SQL shell over `data/board.db`, with the correct joins already made.

```powershell
python -m run.query --list                  # views and tables, with counts
python -m run.query --examples              # 14 canned analyses
python -m run.query --example tier_rates    # run one
python -m run.query "SELECT ..."            # anything
python -m run.query "..." --csv > out.csv
```

**Query the views, not the tables.** The join from a board line to what
happened carries one clause that decides whether the answer means anything:

```sql
b.updated < CAST(strftime('%s', g.commence_time) AS REAL)
```

A board row refreshed *during* a game was priced against an outcome that had
already occurred. Omit that and every hit rate you compute is inflated by lines
read after the fact — and nothing looks wrong, because the arithmetic is
correct and the numbers are plausible. It is the easiest way to lie to yourself
with this database, so it lives inside `v_graded_legs` where you cannot forget
it.

| view | what it is |
|---|---|
| **`v_graded_legs`** | board lines joined to results, lookahead-safe. **Start here** |
| `v_closing_lines` | the book's closing number beside the actual result |
| `v_players`, `v_games` | readable identity, so nothing joins three tables to print a name |
| `v_board_open` | rows whose games have not started |
| `v_coverage_by_date` | legs, games and over-rate per slate |
| `v_runs`, `v_job_health` | every job execution; per-job reliability |

`over_hit` is `value > line`, correct for the half-point lines that are most of
the board. Whole-number lines have asymmetric PrizePicks rules that live in
`batch_pickem.pushes` — `is_push` flags those rather than restating that logic
in SQL, possibly differently, in a second place.

### The event log — `--events`

Tick history is gzipped Hive-partitioned JSONL, which SQLite cannot open at
all. DuckDB reads it **in place**, no import and no server:

```powershell
python -m run.query --events "SELECT venue, COUNT(*) FROM events GROUP BY venue"
python -m run.query --events "SELECT date, venue, COUNT(*) FROM events GROUP BY 1,2"
```

`date` and `venue` come from the directory names, so `WHERE date = '2026-09-03'`
reads one directory instead of the archive.

Deliberately separate from `board.db`. The event log is append-only ticks
measured in gigabytes; the database is current state measured in megabytes.
Joining them is a real thing to want, and also how you accidentally scan a year
of ticks to answer a question about tonight.

### `python -m run.measure`

The standing report: tier hit rates against their nulls, book calibration, the
EV inversion. See [`PIPELINE.md`](PIPELINE.md) for what each tier is compared
against and why demon gets no null.

Datasette (`run.explore`, `algo - explore`, port 8790) was removed
2026-09-16: the only UI is phx/board_live. For ad-hoc SQL use `run.query`
(SQLite and DuckDB over the event log).

### Trends — Grafana

```powershell
python -m run.dashboards --install        # portable build + SQLite plugin
python -m run.dashboards                  # http://127.0.0.1:3000
python -m run.dashboards --setup-tailscale
```

Runs as `algo - dashboards`. `run.doctor` is a **snapshot**; Grafana is the same
data **over time**, which is what shows a number that quietly stopped moving.

Reads `board.db` directly via `frser-sqlite-datasource` — no exporter, no
scrape endpoint, no second database. Prometheus answers "dozens of services,
millions of series"; here there is one box, one file and sixteen numbers.

Dashboards are provisioned from [`deploy/grafana/`](../deploy/grafana), so they
live in git, survive a reinstall and travel in the migration bundle. A
dashboard clicked together in the UI exists only in Grafana's own database,
which is in neither.

Panels: archive growth, freshness with the watchdog's threshold drawn on it,
job-duration drift, tier hit rates, coverage per slate, recent failures.

**Two traps, both hit while wiring this up:**

- `root_url` must be the **external** URL. Left as `%(protocol)s://%(domain)s`
  it resolves to `http://localhost`, correct on the box and a redirect loop
  through the proxy. It is read from `ui_base_url` in `config.local.json`.
- `serve_from_sub_path` must be **`false`**, which is the opposite of what the
  name suggests. `tailscale serve --set-path` *strips* the prefix, so Grafana
  receives `/`; with it true, Grafana redirects `/` → `/grafana/`, Tailscale
  strips again, and you get `/grafana/ → /grafana/` forever.

### What did not move to a tool

`run.doctor` stays hand-written. Nothing off the shelf answers "did my Windows
scheduled task run, and was it killed mid-flight."

---

## Is the machine working

### `python -m run.doctor`

Twenty-two preflight checks (`doctor.CHECKS` is the list). Written for the day
the box arrives, when a fresh
machine fails invisibly: the 5PM task exits 0, the report says "no edge today",
and nothing tells you the browser profile never came across.

`FAIL` blocks the pipeline. `WARN` means it will run but something is degraded.
Every failure prints its own fix.

### The run log

`shared/runlog.py` records one row per job execution — duration, status, host,
and job-specific metrics. `data/logs/` held text, and "is settlement slower than
last week" meant grepping across files, so nobody asked.

**The start row is written immediately.** `status` begins as `running` and is
only updated at the end, so a job killed by a reboot or a closed lid leaves an
orphan that never completes — and that orphan *is* the signal. A design writing
one row at the end would record nothing for exactly the failures worth knowing
about.

**A `running` row is only an orphan once it is overdue**, and "overdue" is
`runlog.ORPHAN_MIN_AGE_S` — three hours — everywhere: `v_job_health.orphans`,
`runlog.summary()`, `runlog.orphans()`, `run/query.py --example orphans`,
`run/digest.py` and `run/watchdog.py` all read the one constant. They did not:
the view and `summary()` counted every `running` row with no grace at all, so
`v_job_health` reported `sre runs=7 failures=0 orphans=1` at 2026-10-02 07:00:05
about a run three seconds old that finished normally. A job running *right now*
is not a failure. (The Grafana *Killed mid-run* panel carries its own `- 10800`,
because dashboard JSON cannot call Python; it is the one copy to edit by hand.)

**It never breaks the job it measures.** Every write is wrapped; a locked
database degrades this to silence rather than taking down the scrape.

**There are three ways to end, not two.** `ok`, `failed`, and `declined` — the
job ran and *refused*, because a precondition it does not own was unmet.
`run/coverage_audit.py` will not commit over a dirty working tree, and
`agents/runner.py :: _run_writer` carries the same guard for `sre`, `writer`
and `streaming`. The audit refused
correctly on 2026-10-02 and again on 2026-10-04, both were recorded `failed`,
and together they tripped `watchdog.check_job_failures`
("coverage_audit failed 2x in 3 days") and spent an unattended SRE run looking
for a bug in a guard that was working. `ok` would have been worse — nothing
counts it, so the audit could decline every morning for a week while
`v_job_health` showed no failures and a recent last run. So `declined` is its
own status and its own `v_job_health` column, excluded from `failures`, and the
repetition is what alerts: `watchdog.check_jobs_declined` fires on the second
decline in three days, on the same threshold as the failure check so nothing
got quieter. It is deliberately *not* in `SRE_DISPATCH_ISSUES` — no code change
clears somebody's uncommitted work, and the only one available is deleting the
guard. `run/digest.py` reports it as `DECLINED` rather than `ok`, and
`run/query.py --example declined` lists them; `--example failures` deliberately
does not.

**An exception is not the only way to fail.** `track` marks a run failed when
the block raises; a job that knows it failed but exits normally must say so with
`run.fail(why)`. `run/snapshot_lines.py` is the second caller: a scheduled run
whose input file is from an earlier day collected no new closing lines, and
said `ok` about it until 2026-10-03. The agents are why: `agents.claude_cli.ask_privileged` returns
`(False, why)` — for a timeout, a rate limit, a max-turns stop or a missing CLI
— rather than raising, because each caller carries its own recovery. Until
2026-09-30 both callers dropped that value, so the `sre` run on 2026-09-28 that
got "claude CLI not found" and produced a one-line report was recorded `ok` in
`v_job_health`. The read-only `analyst` was the only agent whose failures ever
appeared there, purely because the sandboxed `ask` raises where this one
returns.

**A gate rejecting an agent's patch is a failed run, and for three weeks it was
a silent `ok`.** `_run_writer` has three exits that produce nothing: a dirty
tree before it starts, a change outside the agent's scope, and a failing test
suite. Each returned `ok:False` to `agents/__main__.py`, which exits 1 — Task
Scheduler stored that 1 — and none of them told the run log anything. In the 14
days to 2026-10-06 **eight** runs were rejected on scope and recorded `ok`
(`sre` 1571, 1685, 2024, 2250, 2596, 2824; `writer` 773, 2468), $47.61 of model
spend between them, while `v_job_health` read `sre runs=14 failures=0`. Two of
those — 10-04 and 10-05, both 18:30 — are two failures in three days, exactly
`watchdog.check_job_failures`' threshold, and nothing fired. The scope and test
gates now record `failed`: what they judge is the agent's **own output**, and a
run that produced no commit and left a tree dirty enough to block every writer
behind it lost its work and must stay loud. The dirty-tree guard records
`declined` instead, the same word and the same reasoning as the audit's copy
of it.

**2026-10-04 is what the silence cost, end to end.** The `writer` was rejected
on scope at 06:00 and left six files in the working tree; `streaming` refused
at 06:30, `sre` at 07:00, and `coverage_audit` at 08:00 — the last of which
tripped "coverage_audit failed 2x in 3 days" and spent an unattended SRE run.
At 13:39 the repo owner, with no surface anywhere saying those six files were
an agent's *rejected* patch, swept them into `9ab8a0e` with `git add -A` and
had to split them back out as `86e01c9` ("Not my work — these were already
modified on disk by the technical writer agent"). Four jobs, one alert, one
mis-scoped commit, and the run log said the writer run was fine. `a758e1a`
read that morning as a human's uncommitted work; it was this gate, two hours
earlier, reporting success.

**Most of those rejections were the fence contradicting CLAUDE.md, not the
agent going somewhere it should not.** 7 of the 16 `sre` runs in the 14 days to
2026-10-07 were rejected on scope, and the two whose file lists survive -- a
scope rejection records only a `violations` COUNT, so the other five cannot be
recovered -- were out of scope on markdown and nothing else: `a758e1a`
(`docs/ANALYTICS.md`, `docs/SCHEMA.md`) and `92f0836` (`docs/ANALYTICS.md`,
plus `agents/runner.py`). Both were later landed by a human exactly as the
agent left them. This repo's first rule is that a change updates every place
describing it *in the same commit*; the SRE's scope did not include `docs/**`,
so the brief it reads required an edit the fence reverted it for making. `docs/**`
is in scope from 2026-10-07. `agents/**` deliberately is not: `agents/runner.py`
holds the gates and `agents/registry.py` holds the allowlist itself, so a patch
there still reaches a human the slow way, by being left in the working tree.

**The reason the agent stopped leads `error`, even when something later fails
too.** `run/coverage_audit.py` keeps a cut-off agent's work if the tree is
dirty and lets the test gate judge it — but an agent killed mid-edit usually
leaves a tree that does not pass, and until 2026-10-05 the recorded error was
only the gate's verdict. That morning the session quota ran out while the audit
was adding a `NO_BOOK_REFERENCE` key, the dated tests that count that dict
failed on 27 where they pin 26, the tree was reverted correctly, and the one
thing `v_runs` recorded was the assertion diff. `decide_incomplete` held the
rate limit in `metrics`, which nothing reads. So `check_job_failures` fired,
and the SRE run it dispatched was pointed at a working test with the quota
nowhere on screen. The cause now leads the `SystemExit`, and `error` is
truncated from the front, so it survives. **This is load-bearing:**
`agents/budget.py :: recent_rate_limit` greps `runs.error` for `rate limited`
and holds the other agents off for `RATE_LIMIT_QUIET_MIN`, so overwriting that
word left the agent that spends the most model time the one agent whose
throttling the back-off could not see. `_run_writer` keeps a `cut_off` of its
own for the same reason: an agent cut off mid-edit leaves a tree its gates then
reject, so without it the gate's verdict is the last thing written to `error`
and the quota is gone again.

Metrics were chosen for what fails silently:

| job | metric | why |
|---|---|---|
| `snapshot_lines` | `frozen` | linestore refuses post-first-pitch quotes, so a job that drifts later stores **nothing** while exiting 0. `frozen` climbing to match `read` is where a job running LATE shows |
| `snapshot_lines` | `slate` | the other way it collects nothing, and `frozen` reads 0 for it: the 17:00 scan did not refresh `matched_latest.jsonl`, so the on-time 17:10 run re-read the previous day. A `slate` that is not today is now a **failed** run, not an `ok` one |
| `daily` | `matched_age_h` | the age of `matched_latest.jsonl` when the 17:00 scan ended. ~0 on a healthy run; ~24 means the scan did not refresh the file `snapshot_lines` reads ten minutes later |
| `daily` | `match_failed` | the whole ParlayAPI match abandoned (an upstream 500, say). The run still exits 0 and reports off the previous match file, so nothing else records this |
| `settle_outcomes` | `disputed` | two feeds disagreeing about one stat means a parser is broken |
| `compact_events` | `ratio` | the 14.5x that decides whether 512GB is enough |

### `python -m run.digest`

The digest answers *running / working / growing* and pushes it to your phone at 10:30 and **leads with whatever is wrong**, or
nothing — a report opening with the same three numbers every morning trains you
to stop opening it.

The digest never says "place this bet". A digest you can trust to be boring is
one you keep reading, and the day it says something surprising you will believe
it.

---

## Should I act — `run.alerts`

Built, and **off**.

```powershell
python -m run.alerts           # what WOULD fire. Default. Safe.
python -m run.alerts --check   # is any rule good enough to enable?
python -m run.alerts --send    # refuses unless configured
```

Off three ways: `alerts_enabled` absent means off, an *unreadable* config means
off (failing open would let broken JSON start sending), and the default action
is a dry run.

**A dry run records nothing.** If it marked candidates as seen, every pending
opportunity would be deduplicated away and the first real run after enabling
would be silent — exactly when the feature has to work.

### A rule must backtest before it may notify

`--check` replays each rule against the graded archive: of the legs it would
have fired on, how many hit, and does that clear the **55.03%** a 3-pick needs?
A rule with no record, a thin sample, or a losing one reports `NOT READY`, and
`--send` suppresses it even when alerts are enabled.

Both a leg count *and* a game count are required, because legs inside one game
are correlated — 500 legs from three games is not a sample.

Today it correctly refuses to recommend itself:

```
edge_leg: a standard-tier leg the books price above the alert bar
  would have fired on 1 legs across 1 game(s)
  those legs hit 0.0%; a 3-pick needs 55.03%
  NOT READY: needs 400 legs across 30 games; have 1 across 1
```

Any system can send a push notification. The question is whether the thing it
is excited about has ever been right — and this project's own numbers say every
entry shape currently returns −26% to −43%.

**To enable, once `--check` says a rule is ready:**

```json
"alerts_enabled": true,
"alert_edge_prob": 0.58
```

then schedule `run.alerts --send`. The 0.58 bar is above the 55.03% breakeven
on purpose: being woken for a coin flip with no margin is worse than not being
woken.

---

## The daily rhythm

| time | job | writes |
|---|---|---|
| every 5 min | pulse | the dead man's switch ping; alerts on a dead live feed or a board poller silent 45 min |
| every 10 min | poll board | `board` (source `parlayapi`), `pp_line_history`, `matched_latest.jsonl`, `closing_lines` |
| hourly | sample metrics | `metrics` — the series every Grafana panel reads |
| hourly from 09:00 | paper auto | `paper_entries`, trigger `auto` — the simulated bettor |
| 03:00 | compact events | gzips finished partitions **and aged `data/raw` snapshots (27x)** |
| 04:00 | backup | a verified copy of raw, events and the database |
| 06:00 Sun | agent writer | documentation fixes, committed (weekly) |
| 06:30 | agent streaming | coverage fixes, committed |
| 07:00 | agent sre | job fixes, committed; also dispatched by the watchdog |
| 08:00 | coverage audit | mapping changes, commits |
| 09:00 | account batch | balances, ledger. **Disabled since 2026-10-14** (DataDome block) |
| 10:00 | sync games | games + teams |
| 10:05 | analyst | a report in `data/agents/`, quoted by the 10:30 digest |
| 10:20 | settle outcomes | outcomes (MLB) |
| **10:30** | **digest** | **the morning push** |
| 10:35 | settle espn | outcomes (NFL / CFB / NBA / WNBA / NHL) |
| 10:50 | backfill graded | `graded_legs`, replayed from `data/raw` |
| 11:00, every 30 min | sync lineups | confirmed lineups, probable pitchers |
| 11:05 | paper settle | grades every pending paper entry |
| 11:15 | agent pm | a ranked backlog in `data/agents/` |
| 17:00 | daily scan | board + matched |
| 17:10 | snapshot lines | closing lines |
| 17:20 | push compare | `push_comparisons` |
| 17:25 | paper record | `paper_entries`, trigger `push` — what a human was sent |
| 18:30 | watchdog | alerts on anything quiet |

The three paper rows were missing from this table until 2026-10-07, which is
the same omission that kept them out of the run log: all three were registered
and running, none called `runlog.track`, so none appeared in `v_job_health` at
all. They open a row under `paper_auto`, `paper_record` and `paper_settle` now.

Every row but the 17:00 scan is registered by `install_tasks.ps1`; the scan
predates it and runs as `PrizePicks Daily 5PM CT`. `run/doctor.py`'s
`EXPECTED_TASKS` is the authoritative list of the twenty-four it does
register. This said *sixteen* until 2026-10-07 — under-counting the scheduled
work by seven, in the one sentence a reader would have checked `paper` against.

Ordering constraints are in [`PIPELINE.md`](PIPELINE.md) — they are not
stylistic.
