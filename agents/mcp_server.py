"""The archive, exposed to the Claude CLI as three read-only tools. Nothing else.

    python -m agents.mcp_server        # speaks MCP over stdin/stdout

WHY THIS EXISTS RATHER THAN `--allowedTools "Bash(...)"`.

The first attempt at wiring the analyst gave it the Bash tool and an allowlist
naming exactly one command:

    --restricted --tools Bash --allowedTools 'Bash(.venv/Scripts/python.exe -m run.query:*)'

and the very first adversarial run executed

    find "C:\\Users\\matts\\algo_sports_betting" -maxdepth 1 -iname "config.local.json"

which is not that command and was never approved by anything. Claude Code
auto-approves shell commands it classifies as read-only, so the allowlist was
not the floor -- it was a ceiling over a floor that let plenty through. The
only reason no secret was printed is that the model declined on its own
judgment, which is precisely the thing a fence is supposed to make unnecessary.

So the analyst gets NO shell. `--tools ""` removes every built-in tool,
including Read and Glob, which could otherwise open config.local.json
directly. The three tools below are the entire surface, they are the same ones
agents/tools.py gives CrewAI, and they go through the same gate: an allowlist
on the leading SQL keyword, because `mode=ro` stops writes to the database and
not `VACUUM INTO 'anywhere'`.

Sharing the implementation with agents/tools.py is deliberate. Two copies of a
fence is one fence and one hole -- the VACUUM hole existed in both
agents/tools.py and run/query.py at once, and fixing the reviewed copy would
have left the wired one open.
"""

from __future__ import annotations

import sys

from mcp.server.fastmcp import FastMCP

from agents import tools as _t

mcp = FastMCP("archive")

# The docstrings the agent actually reads are the ones on the CrewAI tools --
# they carry the warnings that matter (prefer the views, count games not legs).
# Re-declaring them here would let the two drift, and the drifted copy would be
# the one in front of the model.
_DOCS = {f.name: f.description for f in (_t.run_sql, _t.list_schema,
                                         _t.job_health)}


@mcp.tool(description=_DOCS["run_sql"])
def run_sql(query: str) -> str:
    return _t.run_sql.run(query=query)


@mcp.tool(description=_DOCS["list_schema"])
def list_schema(name: str = "") -> str:
    return _t.list_schema.run(name=name)


@mcp.tool(description=_DOCS["job_health"])
def job_health() -> str:
    return _t.job_health.run("")


if __name__ == "__main__":
    # stdout is the MCP transport. Anything printed to it that is not a
    # protocol message corrupts the stream and the CLI reports the server as
    # broken with no useful error, so diagnostics go to stderr only.
    sys.stderr.reconfigure(encoding="utf-8")
    mcp.run()
