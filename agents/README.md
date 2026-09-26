# Agents

Read-only analysis over the betting archive, traced to Langfuse.

## Setup

Two keys, both free, both optional — nothing in this repo fails without them.

**1. Model.** Codestral's Experiment tier at <https://console.mistral.ai/> —
1B tokens/month, code-specialised. It is the only free allowance sized for
agent work; Groq's 100K tokens *per day* is a handful of turns once a codebase
is in context.

**2. Langfuse.** A Hobby account at <https://cloud.langfuse.com> — 50,000
units/month, 30-day retention. A "unit" is a trace plus its observations and
scores, and one multi-step agent run can burn 20+, so that is a couple of
thousand runs a month rather than 50,000. Daily agents fit; hourly may not.

Add to `config.local.json` (gitignored):

```json
{
  "agent_api_key": "...",
  "langfuse_public_key": "pk-lf-...",
  "langfuse_secret_key": "sk-lf-..."
}
```

`langfuse_host` defaults to the EU cloud; set it for US or self-hosted.
Every key also reads from the environment first — `AGENT_API_KEY`,
`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` — so a scheduled task or a
container can supply them without touching the file.

## Running

```
python -m agents.analyst --dry-run          # show config and prompt, call nothing
python -m agents.analyst                    # the standing questions
python -m agents.analyst --ask "why did graded_legs collapse on 09-24?"
```

Reports land in `data/agents/`.

## The fence

`agents/tools.py` holds the only database handle an agent gets, and it is
opened `mode=ro`. SQLite refuses the write itself — the restriction is not a
sentence in a prompt asking the model to behave. A test asserts that DELETE,
DROP, UPDATE, INSERT and CREATE are all refused, and another asserts the tool
surface is exactly three read tools, so adding a fourth is a deliberate act
that fails a test first.

There is no filesystem tool, no shell tool, and no access to
`config.local.json`.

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

## Adding more agents

Keep the line that makes wide autonomy safe:

> Agents may change what the system **sees**. Only a human changes what it
> **judges**.

Ingestion, coverage, plumbing, jobs and tests are safe to automate — they have
oracles (exit codes, CI, coverage counts). Pricing, tiers, devig, payouts and
correlation are not, because a wrong change there looks like an improvement.
