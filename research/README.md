# research/ — analysis code, and proposed backtesting & ML

This folder is the home for analysis and research, separate from both the
live system (`phx/board_live/`, Elixir) and the production Python job
(`batch_pickem/`). Nothing scheduled imports anything here.

What is here now (moved in 2026-09-16 from `shared/` and `batch_pickem/`,
because nothing scheduled used them):

- `perfstats.py`, `behavior.py`, `fairvalue.py` -- the analysis behind
  `docs/FINDINGS.md` (bootstrap ROI and verdicts, staking/deposit behaviour,
  devig-method sensitivity). FINDINGS cites them; `tests/test_findings_doc.py`
  keeps the citations honest.
- `correlation.py` -- empirical same-team correlation from MLB game logs.
- `optimize.py` + `ev.py` -- the stage-3 entry optimizer, deliberately
  unwired: `tests/test_payout_reachability.py` fails if anything imports it,
  because its flex payout table is unverified.

Code here may import `shared/` and `batch_pickem/`; nothing there may import
this. The backtesting/ML below is still only proposed.

## Why this isn't in `phx/board_live/`

The Elixir/Phoenix app (`phx/board_live/`) is the live streaming / in-memory
matching / control panel / data-lake layer, and as of this reorganization it
covers essentially everything on that path (see
`phx/board_live/lib/board_live/` — `streaming/`, `matching/`,
`recommendations/`, `lake/`, `analytics/`). Deliberately excluded from that
move:

- **Historical backtesting and ML training** — needs a full season (or
  seasons) of game logs, statistical/ML tooling (pandas, numpy, scipy,
  whatever a real model ends up wanting), and iteration speed that a compiled
  BEAM app doesn't offer for this kind of work. Elixir's job is serving today's
  board correctly in real time, not curve-fitting last season.
- **DataDome-bound scraping and account/bet execution** — `batch_pickem/`,
  `prediction/pp_account.py`, `shared/accountstore.py`, etc. stay Python for
  reasons unrelated to this reorganization (browser-fingerprint-sensitive
  scraping, live money) and are out of scope here too.

## Why this isn't just added to `batch_pickem/`

`batch_pickem/` is being kept exactly as it is ("just in case" — a working
fallback daily-pick pipeline), not as the place new research accumulates.
Growing it further would blur "the thing that still runs in production" with
"exploratory research that may or may not go anywhere," which is the opposite
of the readability this reorganization is for.

`research/correlation.py` already does real, empirical same-team
correlation analysis (Pearson correlation + measured joint-probability lift
against MLB Stats API game logs) — anything built here should treat that as
the reference for what "real" (not independence-assumed) correlation
analysis looks like, and can import from `batch_pickem/` (`lineups.py`,
`mlb_stats.py`, `payouts.py`) rather than duplicating it.

## What would actually go here

The concrete gap, called out from day one of the Elixir migration
(`BoardLive.Correlation`'s and `BoardLive.ParlayBuilder`'s moduledocs, and
the Docs tab): every EV number currently shown in the live app —
`fair_prob_over/under` multiplied straight across legs — assumes legs are
**independent**. That's a known simplification, not a measured one. Real work
here would:

1. Backtest `BoardLive.Archive`'s own accumulating output
   (`data/events/date=*/venue=board_live/matched.jsonl[.gz]`) against actual
   settled outcomes, once there's enough history to make that meaningful.
2. Extend `research/correlation.py`'s same-team lift methodology to the
   general (not just same-team) case `BoardLive.ParlayBuilder` builds
   parlays for, to replace its independence assumption with a measured one.
3. Whatever model/feature work follows from (1) and (2) — this is
   intentionally not specified further until (1) exists to learn from.

## Layout

```
research/
  README.md          -- this file
  perfstats.py, behavior.py, fairvalue.py, correlation.py, optimize.py, ev.py
  backtesting/        -- placeholder for (1) above
```

Nothing under here is wired into `run_daily.cmd`, the Elixir app, or any
scheduled task. It has no effect on the running system until someone
actually builds something in it.
