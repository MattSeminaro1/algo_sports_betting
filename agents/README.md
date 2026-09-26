# Agents

Read-only analysis over the betting archive.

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

**All three agents trace**, under the names `analyst`, `coverage_audit` and
`agent_daemon_autofix`, so Langfuse is the one place to see what every agent
was asked, what it answered and what it cost. Until 2026-09-26 only the analyst
did: the other two shelled out to `claude.exe` directly, which meant the agent
that can only READ was the one you could watch, while the two that write code
and push to main left no record at all. Both now go through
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

Failed runs are traced too, at `level="ERROR"`, with the reason as the output.
A trace covering only the runs that worked answers the least interesting
version of "what are my agents doing" — the run worth looking at is the one
that died at 3am.

Tracing never breaks the work: every failure in that path is swallowed and
printed to stderr, because a Langfuse outage taking down the nightly analyst
is worse than a missing trace.

**A model API key** — only for `--backend crew`. Codestral's Experiment tier at
<https://console.mistral.ai/> is 1B tokens/month and the only free allowance
sized for agent work. You do not need it to run the analyst.

```json
{
  "agent_api_key": "...",
  "langfuse_public_key": "pk-lf-...",
  "langfuse_secret_key": "sk-lf-..."
}
```

`langfuse_host` defaults to the EU cloud; set it for US or self-hosted. Every
key reads from the environment first — `AGENT_API_KEY`, `LANGFUSE_PUBLIC_KEY`,
`LANGFUSE_SECRET_KEY` — so a scheduled task can supply them without the file.

## Running

```
python -m agents.analyst --dry-run          # show config and prompt, call nothing
python -m agents.analyst                    # the standing questions
python -m agents.analyst --ask "why did graded_legs collapse on 09-24?"
python -m agents.analyst --backend crew     # CrewAI instead, needs a model key
```

Reports land in `data/agents/`.

## Two permission profiles, and they are not the same fence

Everything below about sandboxing describes **the analyst**, which can only
read. The other two agents exist to change this repository — `coverage_audit`
rewrites `league_markets.py`, `agent_daemon` patches whatever is failing — and
neither can do that through a `SELECT`. They run with
`--dangerously-skip-permissions`.

That is deliberate, and their safety does not come from the permission model.
It comes from the gate on the other side: **a patch must prove itself.** The
failing thing has to pass afterwards AND the full test suite has to stay green,
or the working tree is reset and the attempt parked on an `autofix-failed/`
branch. The bypass buys capability; the test gate is what makes it safe to
leave running overnight.

`build_command` (sealed) and `build_privileged_command` (not) are separate
functions rather than one with a flag, so an edit widening the second cannot
reach the first. `tests/test_claude_cli.py` asserts both independently —
including that the sealed profile has never acquired the bypass.

## The fence (the analyst)

Both backends reach the archive through the same three tools in
`agents/tools.py` — the CLI over MCP (`agents/mcp_server.py`), CrewAI directly
— so there is one fence to get right rather than two to keep in sync.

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
