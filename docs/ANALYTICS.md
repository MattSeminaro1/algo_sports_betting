# The analytics and observability layer

Three questions, three tools:

| question | tool |
|---|---|
| *what does the data say?* | `run.query`, `run.measure`, `/analytics` |
| *is the machine working?* | `run.doctor`, `run.digest`, `/health` |
| *should I act on something?* | `run.alerts` — **off**, and refusing to turn itself on |

---

## What the data says

### `python -m run.query`

A read-only SQL shell over `data/board.db`, with the correct joins already made.

```powershell
python -m run.query --list                  # views and tables, with counts
python -m run.query --examples              # 11 canned analyses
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

### Browsing — Datasette

```powershell
python -m run.explore          # http://127.0.0.1:8790/board/graded_legs
```

Also registered as `algo - explore`, so it comes up with the machine.

There was a hand-rolled `/analytics` page here — a SQL box and some canned
queries. Datasette does that and adds faceting, filters, permalinked queries,
CSV and JSON export, schema browsing and a free API, from a project whose
entire purpose is publishing a SQLite database. **Keeping the hand-rolled
version would have meant maintaining a worse one**, so it was deleted (98 lines
of endpoint plus a page).

Config lives in [`deploy/datasette.yaml`](../deploy/datasette.yaml): every
canned analysis, facets on the tables worth slicing, and a description on each
table saying what it is — including the warning that `board` is a 36-hour cache
and `graded_legs` is the history.

Guards: `sql_time_limit_ms 8000`, `max_returned_rows 2000`. The database is
opened normally rather than `--immutable`, because this one is written to
continuously and immutable mode caches a snapshot that goes stale.

**Datasette ships no authentication.** It binds to localhost; reach it from a
phone the way the rest of this box is reached:

```powershell
tailscale serve --bg --https=8443 http://127.0.0.1:8790
```

### Trends — Grafana

```powershell
python -m run.dashboards --install        # portable build + SQLite plugin
python -m run.dashboards                  # http://127.0.0.1:3000
python -m run.dashboards --setup-tailscale
```

Runs as `algo - dashboards`. `/health` is a **snapshot**; Grafana is the same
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

`/health` stays hand-written. Nothing off the shelf answers "did my Windows
scheduled task run, and was it killed mid-flight."

---

## Is the machine working

### `python -m run.doctor`

Fifteen preflight checks. Written for the day the box arrives, when a fresh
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

**It never breaks the job it measures.** Every write is wrapped; a locked
database degrades this to silence rather than taking down the scrape.

Metrics were chosen for what fails silently:

| job | metric | why |
|---|---|---|
| `snapshot_lines` | `frozen` | linestore refuses post-first-pitch quotes, so a job that drifts later stores **nothing** while exiting 0. `frozen` climbing to match `read` is the only place that shows |
| `settle_outcomes` | `disputed` | two feeds disagreeing about one stat means a parser is broken |
| `compact_events` | `ratio` | the 14.5x that decides whether 512GB is enough |

### `/health` and `python -m run.digest`

The page answers *running / working / growing* in that order. The digest pushes
the same thing to your phone at 10:30 and **leads with whatever is wrong**, or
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
| 03:00 | compact events | gzips finished partitions |
| 08:00 | coverage audit | mapping changes, commits |
| 09:00 | account batch | balances, ledger |
| 10:00 | sync games | games + teams |
| 10:20 | settle outcomes | outcomes |
| **10:30** | **digest** | **the morning push** |
| 17:00 | daily scan | board + matched |
| 17:10 | snapshot lines | closing lines |
| 18:30 | watchdog | alerts on anything quiet |

Ordering constraints are in [`PIPELINE.md`](PIPELINE.md) — they are not
stylistic.
