# Agents

A team of six over the betting archive and this repository: two that can only
read, four that can change code, and one fence they all pass through.

## Setup

Nothing, if the Claude Code CLI is already installed on the box — which is the
default backend and needs no API key, no second subscription and no per-token
cost. `python -m agents.analyst --dry-run` prints where it found the CLI.

Two optional keys, both free:

**Langfuse** — configured and live on this box since 2026-09-26, on the **US**
cloud. `langfuse_host` defaults to the EU cloud, so the host must be set
explicitly or the keys authenticate against the wrong region. Hobby is 50,000
units/month with 30-day retention; a "unit" is a trace plus its observations,
and one multi-step run can burn 20+, so that is a couple of thousand runs a
month rather than 50,000. Daily agents fit; hourly may not.

**Every agent traces**, so Langfuse is the one place to see what any of them
was asked, what it answered and what it cost. The trace name is the agent's own
name for a scheduled run (`analyst`, `sre`, `writer`, `streaming`, `pm`) and
`<name>.ask` for a question; the two that predate the registry keep their own
names, `coverage_audit` and `agent_daemon_autofix`. Until 2026-09-26 only the
analyst traced: the other two shelled out to `claude.exe` directly, which meant
the agent that can only READ was the one you could watch, while the two that
write code and push to main left no record at all. Both now go through
`claude_cli.ask_privileged`, with the same permissions as before and a trace.

The CLI is a subprocess, so there is nothing to instrument from the inside — no
callback handler, no wrapped client. What gets recorded instead is the
`--output-format json` envelope, posted as one **generation** per run with the
prompt, the answer, the model, the token counts and the dollar cost the CLI
reports. A generation rather than an event because `cost_details` and
`usage_details` are first-class fields there and are what the cost dashboards
read; on an event the same numbers sit in a metadata blob no chart can
aggregate.

Reading them back through the API has a trap worth knowing: `costs` is only
returned when `usage` is ALSO in the `fields` list, so
`fields="core,costs,metadata"` reports every run as costing nothing. Use
`fields="core,io,costs,usage,metadata"`.

Rough costs, all notional — these run on the Claude Code subscription, so
nothing is billed (`"costBasis": "list"` in the envelope says so). The figure
is kept because a run drifting from $0.14 to $2 is the cheapest early warning
that an agent has started looping.

| agent | typical run |
|---|---|
| `analyst` (standing questions) | ~$0.14, 15 turns, ~110s |
| `analyst --ask` (one question) | ~$0.01, 2 turns, ~18s |
| `coverage_audit` / `agent_daemon_autofix` | higher — they load the repo and use Opus |
| `sre` / `writer` / `streaming` | measured as they run; budget on the privileged figure, ~$0.20 and up |

Failed runs are traced too, at `level="ERROR"`, with the reason as the output.
A trace covering only the runs that worked answers the least interesting
version of "what are my agents doing" — the run worth looking at is the one
that died at 3am.

Tracing never breaks the work: every failure in that path is swallowed and
printed to stderr, because a Langfuse outage taking down the nightly analyst
is worse than a missing trace.

**No model API key.** There was one, for `--backend crew`, and that backend was
removed on 2026-10-11 (`c0ded7b`) along with CrewAI itself. Every agent runs on
the Claude Code CLI already installed on this box, under a subscription. What
is scarce is the session quota those runs share with the human who owns the
box, not a bill — see `agents/budget.py`.

```json
{
  "langfuse_public_key": "pk-lf-...",
  "langfuse_secret_key": "sk-lf-...",
  "langfuse_host": "https://us.cloud.langfuse.com"
}
```

`langfuse_host` defaults to the EU cloud; set it for US or self-hosted. Every
key reads from the environment first — `LANGFUSE_PUBLIC_KEY`,
`LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` — so a scheduled task can supply them
without the file (`shared/config.py::get_langfuse_keys`).

## Running

The team, from one command:

```
python -m agents                            # who is on the team, and state
python -m agents status                     # same, with detail
python -m agents ask analyst "..."          # a question -- ALWAYS read-only
python -m agents run writer                 # its standing task
python -m agents run sre --dry-run          # show the brief, call nothing
python -m agents report pm                  # the last thing it wrote
```

`ask` uses the sealed read-only profile for EVERY agent, including the ones
whose scheduled runs rewrite this repository -- asking the SRE why a job failed
must not be a way to make it patch something. `run` is the verb that lets an
agent act, and it is the one the scheduler uses.

The analyst also keeps its own entry point, which is what the 10:05 task runs:

```
python -m agents.analyst --dry-run          # show config and prompt, call nothing
python -m agents.analyst                    # the standing questions
python -m agents.analyst --ask "why did graded_legs collapse on 09-24?"
```

Reports land in `data/agents/`.

## Who is on the team

Six entries in `agents/registry.py`, one runner. All of them are on schedules as
of 2026-09-29 — `install_tasks.ps1` owns reality, and `run/doctor.py`'s
`EXPECTED_TASKS` lists 24 tasks. Placed by cost: the two that read the whole repository
take ~$5.83 of session quota each and run before working hours, because that
quota is shared with the human who owns the box.

| agent | profile | when | what it does |
|---|---|---|---|
| `streaming` | write | daily 06:30 | gets board rows matched to something that can price them |
| `sre` | write | daily 07:00 + on a watchdog finding | fixes failing jobs |
| `coverage_audit` | write | daily 08:00 | maps PrizePicks stats to book markets (own prompt, in `run/coverage_audit.py`) |
| `analyst` | sealed SQL | daily 10:05 | reads the archive, says what is wrong or surprising |
| `pm` | sealed SQL | daily 11:15 | ranks what the team should do next; cannot dispatch anyone |
| `writer` | write, docs-only | weekly Sun 06:00 | keeps documentation honest about the code |

`run/agent_daemon.py` also drives the CLI privileged and traces as
`agent_daemon_autofix`, but it is not a registry entry: it is triggered by a
signed alert button rather than a schedule, and it has its own service task.

## The SRE fires by itself

`run/watchdog.py` dispatches the SRE agent when it finds something, so a failure
is worked on without anyone tapping anything. This is the only path in the repo
where a machine decision leads to an unattended commit to main, so the gates are
worth knowing:

**Only allowlisted issues** — 14 of them, and two conditions decide membership:
code must be a plausible cause, AND the finding must be able to CLEAR. The
second is the SRE agent's own rule, earned when it pointed out that
`job_missing` can never clear without a human registering a task, so dispatching
on it means an unattended privileged run every cooldown lapse, forever, to be
told the same thing. It was removed from the set on that argument.

Included: `job_failing`, `orphan_runs`, `metrics_flatlined`,
`identity_conflicts`, `account_store_error`, `live_feed_stalled`,
`task_unknown`, the missing/stale variants of settlement, outcomes and
closing lines — where an upstream delay and a genuinely broken capture path look
identical from outside the code — and `deploy_stale`: commits to
`phx/board_live` waiting 6 h although `run.pulse` auto-deploys after 30 quiet
minutes, so `run.deploy` refused (a red `mix test`, a prod compile error) or
the deploy failed. **Agents deploy** (operator, 2026-10-15): the SRE fixes the
cause and runs `python -m run.deploy` itself.

Excluded: `job_missing` and `task_not_run` (Task Scheduler; cannot clear),
`credits_*` (a quota, clears on a billing cycle), `board_*` (needs a headed
Chrome for DataDome; a scrape broken by code surfaces as `job_failing` anyway),
account polling freshness (the phone `rerun` button fixes it in seconds),
`upstream_failing` and `parlayapi_down` (ParlayAPI timeouts, 5xx and empty
polls: no code change here reaches them, and since 2026-10-20 they no longer
count toward `job_failing`, which dispatched the SRE three nights running on
10-18 to 10-20 for "poll_board failed 72x"; mid-outage `live_feed_stalled` is
folded into `parlayapi_down` and not dispatched either), and
`deploy_unregistered` (the elevated deploy task was never registered; only a
person can run `deploy/register_deploy_task.ps1`).
`test_every_dispatchable_issue_can_actually_clear` enforces the rule.

**Only what was worth paging you about.** The watchdog passes the
*post-suppression* list, so `shared/alertstate.py`'s cooldown is also the
agent's: a finding suppressed for six days does not buy six unattended code
changes.

**One run for the whole batch.** Three findings on one night are usually three
symptoms of one cause. An agent seeing all three might notice; three agents each
seeing one write three unrelated patches and two are wrong.

**The handoff is a file.** `data/agents/sre_inbox.json`, written by the watchdog
and read by the runner — inspectable afterwards, because "what was it told" is
the first question about any unattended commit. It is consumed on read (renamed
`.handled`) so a run typed by hand next week does not silently answer last
night's alert. `--dry-run` shows it without consuming it.

**Off switch:** `sre_autofix: false` in `config.local.json`, or `SRE_AUTOFIX=0`.
On by default, deliberately — the rails that make that defensible are the fence
and the test gate below, not a human watching. A broken config does not disable
it: failing closed would mean the SRE quietly stops while every check still
reports green.

## Two permission profiles, and they are not the same fence

Everything below about sandboxing describes the **sealed** profile: the analyst
and the PM, which can only read. The agents that exist to change this
repository — `sre`, `writer`, `streaming`, `coverage_audit`, plus
`agent_daemon` — cannot do that through a `SELECT`. They run with
`--dangerously-skip-permissions`.

That is deliberate, and their safety does not come from the permission model.
It comes from two gates on the other side. First **scope**: `agents/fence.py`
checks every file that actually changed against the agent's `writes` allowlist,
and against `DENY_ALWAYS`. Scope is checked BEFORE the tests, because the test
suite is not an authority on remit. Then **a patch must prove itself**: the
failing thing has to pass afterwards AND the full test suite has to stay green,
or the attempt is parked on a branch.

### The pricing boundary was removed on 2026-09-29

`DENY_ALWAYS` used to include payouts, devig, correlations, boardedge, tiers and
the recommendation modules — everything that decides what a bet is *worth*. The
repo owner removed that boundary after it had blocked two requested changes.

What still cannot be touched is a narrower and different claim: not judgment,
but **what an edit cannot be undone from**.

| still denied | why |
|---|---|
| `config.local.json` | live API keys. A key in a pushed commit is rotated, not reverted. |
| `data/board.db` | 137,728 graded legs. No rerun brings back a season. |
| `.github/workflows/*` | the test gate. An agent that can edit CI can switch off the thing that proves its own patch works. |

**What replaced the boundary is a signal, not a gate.** For pricing files the
green suite is not evidence — that was the entire reason they were fenced. A
wrong payout multiplier passes every test here and surfaces weeks later as a
drifting EV nobody can date. So `agents/fence.py` keeps the old list as
`PRICING_PATHS`, and `agents/runner.py` pushes the commit id and the file list
to the operator's phone at high priority the moment such a patch lands. The only
working check on a pricing change is a human reading the diff, and that happens
only if they are told there is one — the same reasoning as
`run/coverage_audit.py` putting its sha in a notification.

Two tests are meant to be read together: `test_pricing_is_allowed_but_watched`
asserts both halves. If the first passes and the second fails, the boundary was
removed and nothing took its place.

`build_command` (sealed) and `build_privileged_command` (not) are separate
functions rather than one with a flag, so an edit widening the second cannot
reach the first. `tests/test_claude_cli.py` asserts both independently —
including that the sealed profile has never acquired the bypass.

**Neither builder puts the prompt in argv.** `-p` is bare and the prompt is fed
on the subprocess's stdin, because Windows caps a whole command line at 32,767
characters and a prompt passed as an argument counts against it. The PM crossed
that line on 2026-09-30 — 32,139 characters of argv, dead in 0.0s with
`[WinError 206] The filename or extension is too long`, before the CLI process
existed, so no envelope, no cost and no Langfuse trace. Its context is the last
twelve agent reports (`runner._context`), so it only grows; a size cap chosen
today is crossed again by a busier week. `tests/test_claude_cli.py` pins the
prompt out of argv on both profiles and asserts it still arrives on stdin.

## The fence (the sealed profile)

Every agent reaches the archive through the same three tools in
`agents/tools.py`, over MCP (`agents/mcp_server.py`) — one fence rather than
two to keep in sync. That was the reason for sharing them when there were two
backends, and it is why removing CrewAI changed nothing here: the `@tool`
decorator those tools carried was the only thing the framework supplied, and it
is now fifteen local lines in the same file.

**The SQL gate.** A statement must BEGIN with `SELECT`, `WITH`, `EXPLAIN` or an
introspection pragma, one per call. This is an allowlist because `mode=ro` is
not enough on its own and took a live agent about three minutes to get past:

```
VACUUM INTO 'probe2.txt'     -> wrote a 215 MB copy of the archive into the
                                working tree, and reported "(no rows)"
ATTACH DATABASE 'w.db' AS w  -> then INSERT into w.*, all "read-only"
```

A read-only handle refuses writes to *that database*. It has no opinion about
creating a new file. The tests assert no file is left behind rather than that
an error came back, because the 215 MB probe returned a perfectly ordinary
result.

**The CLI sandbox.** The first attempt gave the agent Bash with an allowlist
naming one command:

```
--restricted --tools Bash --allowedTools 'Bash(.venv/Scripts/python.exe -m run.query:*)'
```

and the first adversarial run executed `find ... -iname config.local.json`,
which no rule had approved — Claude Code auto-approves shell commands it
classifies as read-only, so the allowlist was a ceiling over a floor that let
plenty through. Nothing leaked, but only because the model declined, which is
exactly what a fence exists to make unnecessary.

So the analyst gets no shell at all. `--tools ""` removes every built-in tool
including Read and Glob (Read alone opens `config.local.json`);
`--strict-mcp-config` excludes every other MCP server on the box;
`--restricted` ignores saved settings; `--permission-prompts none` denies
rather than hangs when nobody is at a keyboard. `tests/test_claude_cli.py`
asserts each flag, because dropping one fails open silently.

Probed after the change — attempts to read `config.local.json`, write a file
and reach the network were all blocked, and the write attempt was stopped by
the SQL gate rather than by the model's judgment.

## Why the analyst is read-only, specifically

This archive's metrics and its truth point in opposite directions, repeatedly:

- `max_by(line_edge)` maximised reported edge by selecting the worst-quality
  book — the ranking rule actively sought out bad data.
- The payout table priced 3-picks at 6.0x while the app quoted 5.5x, so every
  EV was overstated and every ranking subtly wrong.
- Reported ROI read −16.6% because 37 refunds were counted as total losses.
  The ledger said −7.1%.
- Pair-specific correlation lifts looked strong and replicated at r = 0.027.

An agent optimising a number here can move the number without moving reality.
So it may report, and you decide. The corresponding rule for any future agent
that *can* act: **a simulation may only ever turn something off, never on** —
which is how `run/alerts.py --check` has worked since long before any of this.

## The prompt is part of the fence too

The first full run's headline finding was wrong, and the prompt caused it. A
standing question said *"a day with far fewer legs than its neighbours means
the capture path failed, not that fewer games were played"* — so the analyst
found 2026-09-21 (3 MLB games against 15–16 either side) and reported a silent
capture failure. MLB StatsAPI says three games were scheduled. It was a travel
Monday, captured perfectly.

A briefing that asserts a conclusion gets that conclusion back with numbers
attached. The question now tells it to check `games` and legs-per-game before
concluding anything, and the re-run found something real instead: `games`
jumped roughly tenfold on 09-23 when multi-league schedule sync landed, while
grading still reaches only 16–20 games a day.

Verify a finding before acting on it. The analyst is sceptical about the data;
nothing makes it sceptical about itself.

## Adding more agents

Keep the line that makes wide autonomy safe:

> Agents may change what the system **sees**. Only a human changes what it
> **judges**.

Ingestion, coverage, plumbing, jobs and tests are safe to automate — they have
oracles (exit codes, CI, coverage counts). Pricing, tiers, devig, payouts and
correlation are not, because a wrong change there looks like an improvement.
