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

# What the last run under each trace name cost, so the caller can record it
# without re-parsing the envelope. Langfuse holds the history; this is for the
# local budget in agents/budget.py, which has to work when Langfuse is not
# configured -- and must keep working, because it is what stops unattended
# agents eating the session quota their owner needs.
LAST_COST: dict[str, float | None] = {}


def owner_home() -> Path | None:
    """The profile of the user this installation belongs to, or None.

    `Path.home()` IS WRONG IN THE CONTEXT THAT MATTERS. board_live runs as a
    Windows service under LocalSystem, so when the Agents tab shells out to
    `python -m agents`, Path.home() resolves to

        C:\\Windows\\system32\\config\\systemprofile

    and both things the CLI needs live in the real user's profile instead:

      * the executable, at ~/.local/bin/claude.exe -- not on the MACHINE PATH,
        only the user's, so shutil.which finds nothing under the service either
      * THE OAUTH TOKEN, in ~/.claude.json. This is the half that would have
        made a PATH-only fix look correct and still fail: the exe would launch
        and then report itself unauthenticated.

    So the profile is derived from where this repository actually sits, which is
    true regardless of which account is running the process, and VERIFIED by
    looking for the CLI's own files rather than assumed from the path shape --
    a repo at D:\\code\\thing has no profile above it and should return None
    rather than a confident wrong answer.
    """
    override = os.environ.get("CLAUDE_HOME")
    if override and Path(override).is_dir():
        return Path(override)

    def looks_like_profile(d: Path) -> bool:
        return ((d / ".claude.json").exists()
                or (d / ".local" / "bin" / "claude.exe").exists()
                or (d / ".local" / "bin" / "claude").exists())

    # Path.home() first: correct whenever the process runs as the human, which
    # is every interactive and scheduled-task invocation.
    here = Path.home()
    if looks_like_profile(here):
        return here
    # Then upwards from the repo. On Windows an install under C:\Users\<name>\
    # puts the profile two levels up from agents/; the loop does not assume the
    # depth.
    for parent in ROOT.resolve().parents:
        if looks_like_profile(parent):
            return parent
    return None


def find_cli() -> str | None:
    """The claude executable, or None.

    Order matters: an explicit override wins, then PATH (correct interactively),
    then the owning user's profile -- which is the only one of the three that
    works from a LocalSystem service. See owner_home.
    """
    override = os.environ.get("CLAUDE_CLI")
    if override and Path(override).exists():
        return override

    found = shutil.which("claude")
    if found:
        return found

    for base in (Path.home(), owner_home()):
        if base is None:
            continue
        for c in (base / ".local" / "bin" / "claude.exe",
                  base / ".local" / "bin" / "claude"):
            if c.exists():
                return str(c)
    return None


def cli_env() -> dict:
    """Environment for the CLI subprocess, with the profile corrected.

    FINDING THE EXECUTABLE IS NOT ENOUGH. The CLI reads its OAuth credentials
    from ~/.claude.json, so launched from a LocalSystem service it finds the
    systemprofile directory, no credentials, and fails as if unauthenticated --
    which reads like a login problem rather than an environment one.

    USERPROFILE and HOME are both set because Python resolves Path.home() from
    USERPROFILE on Windows while the CLI is a Node program that honours HOME.
    """
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    home = owner_home()
    if home:
        env["USERPROFILE"] = str(home)
        env["HOME"] = str(home)
        # The per-user bin, so anything the CLI shells out to resolves too.
        user_bin = str(home / ".local" / "bin")
        if user_bin not in env.get("PATH", ""):
            env["PATH"] = user_bin + os.pathsep + env.get("PATH", "")
    return env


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


def build_privileged_command(cli: str, model: str | None = None) -> list[str]:
    """The argv for an agent that has to WRITE CODE. Deliberately not sandboxed.

    TWO PROFILES, TWO FUNCTIONS, ON PURPOSE. `build_command` above is sealed --
    no shell, no filesystem, three read-only SQL tools. This one is the
    opposite: coverage_audit rewrites league_markets.py and agent_daemon
    patches whatever is failing, and neither can do that through a SELECT.

    They are separate functions rather than one with a flag because a flag is
    something you can pass wrongly. A widening edit made here cannot reach the
    analyst, and tests/test_claude_cli.py asserts the sealed profile's flags
    independently.

    WHAT KEEPS THIS HONEST is not the permission model, which is off. It is
    that both callers gate the result: the patch must make the failing thing
    pass AND leave the test suite green, or the working tree is reset and the
    attempt parked on a branch. The permission bypass buys capability; the
    test gate is what makes it safe to leave running overnight.
    """
    # NO PROMPT OPERAND -- `-p` is bare and the prompt arrives on stdin; see
    # _invoke. The prompt is not an argument in either profile.
    cmd = [cli, "-p",
           "--dangerously-skip-permissions",
           # The envelope is the only reason this differs from the old raw
           # subprocess call: it carries the cost, tokens and turn count that
           # make the run visible in Langfuse. Without it these two agents --
           # the ones that push to main -- were the ones nobody could see.
           # STREAM-JSON SO THE FENCE KNOWS WHOSE EDIT IT IS JUDGING.
           #
           # `json` returns one envelope at the end and nothing about what
           # happened on the way, so agents/fence.py had to infer authorship
           # from `git status` -- and a diff cannot tell the agent's edit from
           # one a human made during the forty-five minutes it was running.
           # That ambiguity is the whole reason a scope rejection used to leave
           # the tree dirty rather than revert it, which cost thirteen declined
           # runs in the three days to 2026-10-11.
           #
           # stream-json emits one NDJSON line per message, and an assistant
           # message carries its `tool_use` blocks with `input.file_path`. So
           # the agent's OWN Edit/Write calls are recorded, and the git diff
           # becomes a cross-check rather than the evidence. The last line is
           # `{"type":"result", ...}` -- the identical envelope `json` produced,
           # with the same cost and token fields -- so nothing downstream of
           # _invoke changes.
           #
           # --verbose is REQUIRED by the CLI alongside -p and stream-json, not
           # a debugging preference; without it the format is refused.
           #
           # THE SEALED PROFILE IS DELIBERATELY NOT CHANGED. It holds
           # `--tools ""` and cannot edit anything, so there is no authorship to
           # record, and the analyst is the one path where a parsing change
           # would buy nothing and risk a nightly report.
           "--output-format", "stream-json", "--verbose"]
    if model:
        cmd += ["--model", model]
    return cmd


# Tools that change a file on disk, and the key each one names it with.
_WRITE_TOOLS = {"Write": "file_path", "Edit": "file_path",
                "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}

# trace_name -> the files that run's agent edited, as IT reported them.
LAST_FILES: dict[str, list[str]] = {}


def _parse_stream(stdout: str) -> tuple[dict | None, list[str]]:
    """(final result envelope, files the agent edited) from NDJSON output.

    TOLERANT BY DESIGN, because this sits in front of the two agents that push
    to main. A line that will not parse is skipped rather than fatal, and a
    stdout that is not NDJSON at all returns (None, []) so the caller falls
    back to reading it as a single JSON document -- which is exactly what the
    sealed profile still produces.
    """
    doc: dict | None = None
    files: list[str] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "result":
            doc = ev
        elif ev.get("type") == "assistant":
            content = (ev.get("message") or {}).get("content") or []
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") != "tool_use":
                    continue
                key = _WRITE_TOOLS.get(block.get("name") or "")
                if not key:
                    continue
                path = (block.get("input") or {}).get(key)
                if isinstance(path, str) and path and path not in files:
                    files.append(path)
    return doc, files


def build_command(cli: str, config_path: Path,
                  model: str | None = None) -> list[str]:
    """The exact argv. Separated out so a test can assert on it.

    Every flag here is load-bearing; see the module docstring for which hole
    each one closes.

    THE PROMPT IS NOT HERE. It goes on stdin -- see _invoke -- because argv has
    a hard ceiling and the prompt is the one part of this that grows.
    """
    cmd = [cli, "-p",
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
           seconds: float, tools: list[str] | None = None) -> None:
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
    # RECORDED BEFORE THE LANGFUSE GUARD, deliberately. The budget must know
    # what the team has spent whether or not tracing is configured; tying the
    # spend figure to an optional integration is how the cap silently stops
    # applying the day someone's keys expire.
    LAST_COST[name] = (doc or {}).get("total_cost_usd")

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
                # The SEALED toolset for the analyst; None for a privileged
                # run, where the honest answer is "everything" and naming three
                # read-only tools would make the trace claim a fence that is
                # not there.
                "tools": tools,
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

    cmd = build_command(cli, config_path, model)
    if system:
        cmd += ["--append-system-prompt", system]

    if verbose:
        print(f"$ {cli} -p ... --tools '' --strict-mcp-config "
              f"--allowedTools {' '.join(TOOLS)}", file=sys.stderr)

    ok, answer = _invoke(cmd, prompt, trace_name, timeout, tools=TOOLS)
    if not ok:
        raise RuntimeError(answer)
    return answer


def ask_privileged(prompt: str, trace_name: str, timeout: int = 1500,
                   model: str | None = None) -> tuple[bool, str]:
    """Run an agent that may change this repository. Returns (ok, what it said).

    Returns rather than raises, because both callers already branch on the
    outcome and carry their own recovery -- coverage_audit resets the working
    tree, the daemon parks the attempt on a branch. Raising would make each of
    them re-wrap it in a try and lose the text they send to the phone.

    See build_privileged_command for why this is a separate function from the
    sandboxed `ask` rather than a flag on it.
    """
    cli = find_cli()
    if not cli:
        return False, "claude CLI not found. Install it, or put it on PATH."
    cmd = build_privileged_command(cli, model)
    return _invoke(cmd, prompt, trace_name, timeout)


def _invoke(cmd: list[str], prompt: str, trace_name: str, timeout: int,
            tools: list[str] | None = None) -> tuple[bool, str]:
    """Run the CLI, trace the result, return (ok, text). Shared by both profiles.

    ONE RUNNER, so tracing cannot be present on one path and missing on the
    other -- which is exactly the state this repo was in: the read-only analyst
    was traced and the two agents that push to main were not.

    THE PROMPT GOES ON STDIN, not in argv, and that is load-bearing on Windows.
    CreateProcess caps a whole command line at 32,767 characters, and a prompt
    passed as `-p <prompt>` counts against it. The PM crossed that line on
    2026-09-30: its argv reached 32,139 characters and the run died in 0.0s with

        FileNotFoundError: [WinError 206] The filename or extension is too long

    -- before the CLI existed, so there was no envelope, no cost and no trace,
    and the error names a filename when nothing was wrong with any path.
    The PM's context is the last twelve agent reports at 2,500 characters each
    (agents/runner.py::_context), so it only GROWS: a cap chosen today is
    crossed again by a busier week. stdin has no such ceiling, so the size of
    what an agent is told stops being a function of the platform.
    """
    started = time.monotonic()
    try:
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                           cwd=ROOT, timeout=timeout, encoding="utf-8",
                           errors="replace", env=cli_env())
    except subprocess.TimeoutExpired:
        seconds = time.monotonic() - started
        why = f"claude timed out after {timeout // 60} min"
        # A TIMEOUT IS TRACED TOO. It is the most expensive outcome there is --
        # the whole wall clock spent with nothing to show -- and the least
        # visible anywhere else, because the process produced no envelope at
        # all, so there is no cost line and no session id to chase.
        _trace(trace_name, prompt, f"FAILED: {why}", None, seconds, tools)
        return False, why
    seconds = time.monotonic() - started

    # NDJSON FIRST (the privileged profile), then a single document (the sealed
    # one), then plain text. A CLI that fell back to prose should still produce
    # a report rather than a parse error.
    doc, edited = _parse_stream(r.stdout)
    LAST_FILES[trace_name] = edited
    if doc is None:
        try:
            doc = json.loads(r.stdout)
        except json.JSONDecodeError:
            doc = None

    # TRACE THE FAILURES TOO. A trace that only covers the runs that worked
    # answers the least interesting version of "what are my agents doing" --
    # the run you want to look at is the one that died at 3am.
    if doc and doc.get("is_error"):
        why = _explain(doc)
        _trace(trace_name, prompt, f"FAILED: {why}", doc, seconds, tools)
        return False, why
    if r.returncode != 0:
        why = f"claude exited {r.returncode}: {(r.stderr or r.stdout)[:600]}"
        _trace(trace_name, prompt, f"FAILED: {why}", doc, seconds, tools)
        return False, why

    answer = (r.stdout.strip() if doc is None
              else str(doc.get("result", "")).strip())
    _trace(trace_name, prompt, answer, doc, seconds, tools)
    return True, answer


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
