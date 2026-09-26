"""Run an agent on the Claude CLI already installed on this box.

WHY THE CLI AND NOT A MODEL API. The analyst was originally built around
CrewAI plus Codestral, which meant a second API key, a second rate limit and a
weaker model, to do a job the CLI on this machine already does under a
subscription that is paid for. There is no Codestral key to acquire and no
per-token cost here.

THE SANDBOX IS THE POINT, and it is not the one I tried first. Handing the
agent Bash with an allowlist naming one command did not work: Claude Code
auto-approves shell commands it judges read-only, and the first adversarial run
executed a `find` for config.local.json that no rule had approved. See
agents/mcp_server.py for the full account.

What is enforced here instead:

    --tools ""            no built-in tools AT ALL. No Bash, no Read, no Glob,
                          no WebFetch. Read alone would open config.local.json.
    --mcp-config          the archive server, which is three read-only SQL
                          tools over a `mode=ro` handle behind a keyword
                          allowlist.
    --strict-mcp-config   ignore every OTHER MCP server configured on this box.
                          Without it the analyst inherits whatever is installed
                          -- Gmail, Drive, Wix -- none of which it should see.
    --restricted          ignore user/project/local settings, so a permission
                          someone granted interactively months ago does not
                          silently widen this.
    --permission-prompts none
                          nobody is at a keyboard. Anything that would prompt
                          is DENIED rather than left hanging.
    --allowedTools        the three MCP tools by name, so even they are
                          explicit rather than inherited.

The result is an agent that can run SELECTs against the archive and write
English, and has no other capability of any kind.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from shared.config import get_langfuse_keys

ROOT = Path(__file__).resolve().parent.parent

# The three tools agents/mcp_server.py exposes, as the CLI names them.
TOOLS = ["mcp__archive__run_sql", "mcp__archive__list_schema",
         "mcp__archive__job_health"]

# Turns, not tokens: enough to look at the schema, ask several questions and
# follow one up, and not enough to grind in a loop overnight.
MAX_TURNS = 40


def find_cli() -> str | None:
    """The claude executable, or None.

    `shutil.which` first so a PATH install wins, then the default install
    location -- on this box it is under ~/.local/bin and NOT on PATH for a
    scheduled task, which is the environment this actually has to work in.
    """
    found = shutil.which("claude")
    if found:
        return found
    for c in (Path.home() / ".local" / "bin" / "claude.exe",
              Path.home() / ".local" / "bin" / "claude"):
        if c.exists():
            return str(c)
    return None


def mcp_config() -> dict:
    """The archive server, launched with THIS repo's interpreter.

    sys.executable, not "python": a scheduled task runs with whatever
    interpreter the task was registered with, and the system one has neither
    crewai nor mcp installed. The failure mode is the server dying at startup
    and the CLI reporting no tools, which reads as the model refusing to work.
    """
    return {"mcpServers": {"archive": {
        "command": sys.executable,
        "args": ["-m", "agents.mcp_server"],
        "cwd": str(ROOT),
        "env": {"PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"},
    }}}


def build_command(prompt: str, cli: str, config_path: Path,
                  model: str | None = None) -> list[str]:
    """The exact argv. Separated out so a test can assert on it.

    Every flag here is load-bearing; see the module docstring for which hole
    each one closes.
    """
    cmd = [cli, "-p", prompt,
           "--tools", "",
           "--mcp-config", str(config_path),
           "--strict-mcp-config",
           "--restricted",
           "--permission-prompts", "none",
           "--allowedTools", *TOOLS,
           "--max-turns", str(MAX_TURNS),
           "--output-format", "json"]
    if model:
        cmd += ["--model", model]
    return cmd


def _trace(name: str, prompt: str, result: str, doc: dict | None,
           seconds: float) -> None:
    """Record one run to Langfuse, if keys are configured. Never fatal.

    THE CLI IS A SUBPROCESS, so there is nothing to instrument from the inside
    -- no callback handler, no wrapped client. What comes back instead is the
    `--output-format json` envelope, which carries the model, the token counts,
    the cost and the turn count. That is enough for the question this is for:
    what did the agent ask, what did it answer, how much did it cost, and is
    the cost drifting.

    It posts AFTER the run rather than streaming during it. A run that dies is
    therefore untraced, which is the one case you would most like to see -- so
    failures are traced too, with the error as the output.

    Observability must never break the work it observes: every failure here is
    swallowed, because a Langfuse outage taking down the nightly analyst would
    be a worse outcome than a missing trace.
    """
    public, secret, host = get_langfuse_keys()
    if not (public and secret):
        return
    try:
        from langfuse import Langfuse

        lf = Langfuse(public_key=public, secret_key=secret, host=host)
        doc = doc or {}
        usage = doc.get("usage") or {}
        models = list((doc.get("modelUsage") or {}).keys())

        # A GENERATION, NOT AN EVENT. Both carry input, output and metadata --
        # but `cost_details` and `usage_details` are first-class fields only on
        # a generation, and they are what Langfuse's cost and token dashboards
        # read. On an event the same numbers sit in a metadata blob that no
        # chart can aggregate, which makes "what are my agents spending" a
        # question you can only answer by reading runs one at a time.
        gen = lf.start_observation(
            name=name, as_type="generation",
            input=prompt, output=result,
            model=models[0] if models else None,
            usage_details={
                k: v for k, v in (
                    ("input", usage.get("input_tokens")),
                    ("output", usage.get("output_tokens")),
                    ("cache_read_input_tokens",
                     usage.get("cache_read_input_tokens")),
                ) if v is not None},
            # The CLI reports dollars directly, so pass them through rather
            # than letting Langfuse re-derive a price from a token count and a
            # model name it may not have in its price table.
            cost_details=({"total": doc["total_cost_usd"]}
                          if doc.get("total_cost_usd") is not None else None),
            level="ERROR" if doc.get("is_error") else "DEFAULT",
            metadata={
                "all_models": models,
                "turns": doc.get("num_turns"),
                "seconds": round(seconds, 1),
                "tools": TOOLS,
                "session_id": doc.get("session_id"),
                "terminal_reason": doc.get("terminal_reason"),
            })
        gen.end()
        lf.flush()
    except Exception as e:  # noqa: BLE001 -- a trace is never worth a failure
        print(f"langfuse trace skipped: {type(e).__name__}: {e}",
              file=sys.stderr)


def ask(prompt: str, system: str | None = None, model: str | None = None,
        timeout: int = 1800, verbose: bool = True,
        trace_name: str = "analyst") -> str:
    """Put a question to the sandboxed analyst and return its answer."""
    cli = find_cli()
    if not cli:
        raise RuntimeError(
            "claude CLI not found. Install it, or put it on PATH -- "
            "https://claude.com/claude-code")

    config_path = ROOT / "data" / "agents" / "mcp.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(mcp_config(), indent=2), encoding="utf-8")

    cmd = build_command(prompt, cli, config_path, model)
    if system:
        cmd += ["--append-system-prompt", system]

    if verbose:
        print(f"$ {cli} -p ... --tools '' --strict-mcp-config "
              f"--allowedTools {' '.join(TOOLS)}", file=sys.stderr)

    started = time.monotonic()
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT,
                       timeout=timeout, encoding="utf-8", errors="replace",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    seconds = time.monotonic() - started

    # --output-format json wraps the answer, but a CLI that fell back to plain
    # text should still produce a report rather than a parse error.
    try:
        doc = json.loads(r.stdout)
    except json.JSONDecodeError:
        doc = None

    # TRACE THE FAILURES TOO, before raising. A trace that only covers the runs
    # that worked answers the least interesting version of "what are my agents
    # doing" -- the run you want to look at is the one that died at 3am.
    if doc and doc.get("is_error"):
        why = _explain(doc)
        _trace(trace_name, prompt, f"FAILED: {why}", doc, seconds)
        raise RuntimeError(why)
    if r.returncode != 0:
        why = f"claude exited {r.returncode}: {(r.stderr or r.stdout)[:600]}"
        _trace(trace_name, prompt, f"FAILED: {why}", doc, seconds)
        raise RuntimeError(why)

    answer = r.stdout.strip() if doc is None else str(doc.get("result", "")).strip()
    _trace(trace_name, prompt, answer, doc, seconds)
    return answer


def _explain(doc: dict) -> str:
    """One readable line out of the CLI's error envelope.

    The envelope is ~2 KB of token accounting with the actual message -- "hit
    your session limit, resets 6pm" -- buried near the end. Printing the whole
    thing buries the one sentence a person needs, and a scheduled run that
    fails this way must say WHY in its first line or it looks like the agent
    itself broke.
    """
    msg = str(doc.get("result") or "").strip() or "no message"
    status = doc.get("api_error_status")
    if status == 429:
        return f"rate limited: {msg}"
    turns = doc.get("num_turns")
    if doc.get("terminal_reason") == "max_turns" or (
            turns and turns >= MAX_TURNS):
        return (f"hit the {MAX_TURNS}-turn ceiling before finishing. Ask a "
                f"narrower question, or raise MAX_TURNS.")
    return f"agent failed ({doc.get('terminal_reason') or status}): {msg}"
