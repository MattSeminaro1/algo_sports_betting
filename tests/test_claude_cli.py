"""The analyst's sandbox is a list of CLI flags, so the list is asserted.

Every flag in `build_command` closes a specific hole, and dropping one fails
open silently -- the agent keeps working, with more reach than intended, and
nothing says so. The first wiring attempt is the reason this file exists: it
used `--allowedTools 'Bash(...)'` naming one command, and the first adversarial
run executed an unapproved `find` for config.local.json, because Claude Code
auto-approves shell commands it judges read-only. The allowlist was never the
floor.
"""

import json

import pytest

from agents import claude_cli


@pytest.fixture
def cmd(tmp_path):
    return claude_cli.build_command("claude.exe", tmp_path / "mcp.json")


def test_no_builtin_tools_at_all(cmd):
    """`--tools ""` is the load-bearing one.

    Not just Bash: Read alone opens config.local.json, Glob finds it, WebFetch
    ships it somewhere. The agent's entire surface has to come from MCP.
    """
    assert "--tools" in cmd
    assert cmd[cmd.index("--tools") + 1] == ""


def test_other_mcp_servers_are_excluded(cmd):
    """Without this the analyst inherits every server configured on the box."""
    assert "--strict-mcp-config" in cmd


def test_saved_permissions_cannot_widen_it(cmd):
    """A permission granted interactively months ago must not apply here."""
    assert "--restricted" in cmd


def test_nothing_can_prompt(cmd):
    """Nobody is at a keyboard; a prompt must deny, not hang."""
    assert "--permission-prompts" in cmd
    assert cmd[cmd.index("--permission-prompts") + 1] == "none"


def test_only_the_three_archive_tools_are_allowed(cmd):
    i = cmd.index("--allowedTools")
    named = cmd[i + 1:i + 1 + len(claude_cli.TOOLS)]

    assert named == claude_cli.TOOLS
    assert all(t.startswith("mcp__archive__") for t in named)


def test_it_cannot_grind_forever(cmd):
    assert "--max-turns" in cmd


def test_the_mcp_server_runs_on_this_repos_interpreter(tmp_path):
    """A scheduled task's `python` is the system one, which lacks mcp/crewai.

    The failure is the server dying at startup and the CLI reporting no tools,
    which reads as the model refusing to work rather than as a broken launch.
    """
    import sys

    cfg = claude_cli.mcp_config()["mcpServers"]["archive"]

    assert cfg["command"] == sys.executable
    assert cfg["args"] == ["-m", "agents.mcp_server"]


def test_the_mcp_server_exposes_exactly_the_allowed_tools():
    """The two lists are written in different files and must not drift."""
    import asyncio

    from agents.mcp_server import mcp

    served = {t.name for t in asyncio.run(mcp.list_tools())}
    allowed = {t.rsplit("__", 1)[-1] for t in claude_cli.TOOLS}

    assert served == allowed, f"served={served} allowed={allowed}"


# TWO PERMISSION PROFILES, AND THEY MUST NOT CONVERGE.
#
# `build_command` is the sealed analyst: no shell, no filesystem, three
# read-only SQL tools. `build_privileged_command` is for the agents that
# rewrite this repo and push to main. They are separate functions rather than
# one with a flag precisely so an edit widening the second cannot reach the
# first -- and these tests fail if it ever does.

def test_the_sealed_profile_never_bypasses_permissions(cmd):
    """The single flag that would undo every other assertion in this file."""
    assert "--dangerously-skip-permissions" not in cmd


def test_the_privileged_profile_is_deliberately_not_sandboxed():
    """It has to write code. A fence here would mean it silently does nothing.

    Asserted rather than assumed, because the safety of this path does NOT
    come from permissions -- it comes from both callers gating on the test
    suite and resetting the tree when a patch cannot prove itself.
    """
    priv = claude_cli.build_privileged_command("claude.exe")

    assert "--dangerously-skip-permissions" in priv
    assert "--tools" not in priv, "a toolset here would cripple the patcher"
    assert "--restricted" not in priv


def test_the_privileged_profile_still_returns_the_envelope():
    """No envelope, no cost and no token count -- so no visibility, which is
    the entire reason this path stopped being a raw subprocess call.

    `stream-json` since 2026-10-11, whose LAST line is the identical result
    envelope `json` produced -- same cost and token fields -- plus one NDJSON
    line per message on the way, which is where the agent's own Edit/Write
    calls come from. The fence used to infer authorship from `git status` and
    could not tell the agent's edit from a human's during the run.
    """
    priv = claude_cli.build_privileged_command("claude.exe")

    assert "--output-format" in priv
    assert priv[priv.index("--output-format") + 1] == "stream-json"
    # The CLI REFUSES stream-json with -p unless --verbose is present, so this
    # is a requirement rather than a debugging preference.
    assert "--verbose" in priv


def test_the_sealed_profile_is_left_on_the_plain_envelope(tmp_path):
    """It holds `--tools ""` and cannot edit anything, so there is no
    authorship to record -- and the analyst is the one path where a parsing
    change would buy nothing and risk a nightly report."""
    cmd = claude_cli.build_command("claude.exe", tmp_path / "mcp.json")

    assert cmd[cmd.index("--output-format") + 1] == "json"


# ------------------------------------- the agent's own account of what it wrote

def test_the_write_tools_an_agent_used_are_recorded():
    stream = "\n".join([
        '{"type":"system","subtype":"init"}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use",'
        '"name":"Write","input":{"file_path":"a/b.py","content":"x"}}]}}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use",'
        '"name":"Edit","input":{"file_path":"c/d.ex"}}]}}',
        '{"type":"result","result":"done","total_cost_usd":0.1}',
    ])

    doc, files = claude_cli._parse_stream(stream)

    assert files == ["a/b.py", "c/d.ex"]
    assert doc["result"] == "done", "the envelope was lost"


def test_a_read_only_tool_is_not_an_edit():
    """Read and Bash are not authorship claims. Bash especially: an agent can
    edit through it, which is why this list never narrows the scope check."""
    stream = ('{"type":"assistant","message":{"content":[{"type":"tool_use",'
              '"name":"Read","input":{"file_path":"secrets.py"}}]}}')

    _doc, files = claude_cli._parse_stream(stream)

    assert files == []


def test_a_single_json_document_is_not_mistaken_for_a_stream():
    """The sealed profile still returns one object, and _invoke falls back to
    json.loads when this returns no result event."""
    doc, files = claude_cli._parse_stream('{"result":"hello","is_error":false}')

    assert doc is None and files == []


def test_an_unparseable_line_is_skipped_rather_than_fatal():
    """This sits in front of the two agents that push to main."""
    stream = "\n".join([
        "not json at all",
        '{"type":"assistant","message":{"content":[{"type":"tool_use",'
        '"name":"Write","input":{"file_path":"a.py"}}]}}',
        "{truncated",
        '{"type":"result","result":"ok"}',
    ])

    doc, files = claude_cli._parse_stream(stream)

    assert files == ["a.py"] and doc["result"] == "ok"


def test_the_same_file_edited_twice_is_listed_once():
    stream = "\n".join([
        '{"type":"assistant","message":{"content":[{"type":"tool_use",'
        '"name":"Edit","input":{"file_path":"a.py"}}]}}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use",'
        '"name":"Edit","input":{"file_path":"a.py"}}]}}',
    ])

    _doc, files = claude_cli._parse_stream(stream)

    assert files == ["a.py"]


def test_a_privileged_run_reports_failure_rather_than_raising(monkeypatch):
    """Both callers branch on the result and have their own recovery."""
    monkeypatch.setattr(claude_cli, "find_cli", lambda: None)

    ok, why = claude_cli.ask_privileged("q", trace_name="t")

    assert ok is False
    assert "not found" in why


def test_a_timeout_is_traced_not_swallowed(monkeypatch):
    """The most expensive outcome there is, and invisible everywhere else --
    the process dies with no envelope, so no cost line and no session id."""
    import subprocess

    traced = {}

    def boom(*_a, **_k):
        raise subprocess.TimeoutExpired(cmd="claude", timeout=1500)

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(claude_cli, "_trace",
                        lambda *a, **k: traced.update(name=a[0], out=a[2]))

    ok, why = claude_cli._invoke(["claude"], "p", "trace-me", 1500)

    assert ok is False and "timed out" in why
    assert traced.get("name") == "trace-me", "a timeout must still be traced"
    assert "FAILED" in traced.get("out", "")


def test_both_profiles_share_one_runner():
    """Tracing on one path and missing on the other is the bug this fixes."""
    import inspect

    for fn in (claude_cli.ask, claude_cli.ask_privileged):
        assert "_invoke" in inspect.getsource(fn), \
            f"{fn.__name__} does not go through the traced runner"


# A RATE LIMIT MUST READ AS A RATE LIMIT. The CLI's error envelope is ~2 KB of
# token accounting with the message buried in it; a scheduled run that dumps
# the whole thing looks like the agent broke rather than like a quota reset.
def test_a_rate_limit_says_so():
    msg = claude_cli._explain({
        "is_error": True, "api_error_status": 429,
        "result": "You've hit your session limit - resets 6pm"})

    assert msg.startswith("rate limited:")
    assert "6pm" in msg


def test_hitting_the_turn_ceiling_says_what_to_do():
    msg = claude_cli._explain({"is_error": True, "terminal_reason": "max_turns",
                               "num_turns": claude_cli.MAX_TURNS})

    assert "narrower question" in msg


def test_an_unknown_failure_still_carries_its_message():
    msg = claude_cli._explain({"is_error": True, "result": "kaboom"})

    assert "kaboom" in msg


def test_the_config_written_is_valid_json(tmp_path):
    assert json.loads(json.dumps(claude_cli.mcp_config()))


# THE PROMPT MUST NOT BE AN ARGUMENT, on either profile.
#
# Windows CreateProcess caps a command line at 32,767 characters. On
# 2026-09-30 the PM's argv reached 32,139 and the run died in 0.0s with
# "[WinError 206] The filename or extension is too long" -- before the CLI
# process existed, so it produced no envelope, no cost and no trace, and the
# message named a filename when no path was wrong.
#
# The PM's prompt is the last twelve agent reports (agents/runner.py::_context)
# and therefore only grows, so this is not a threshold to raise. Both tests
# below pin the fix to the argv rather than to a size limit: a prompt that is
# not in argv cannot exhaust argv.

def test_the_sealed_profile_does_not_put_the_prompt_in_argv(cmd):
    assert "-p" in cmd
    assert cmd[cmd.index("-p") + 1].startswith("--"), \
        "a prompt operand after -p counts against the 32,767-char argv limit"


def test_the_privileged_profile_does_not_put_the_prompt_in_argv():
    priv = claude_cli.build_privileged_command("claude.exe")

    assert "-p" in priv
    assert priv[priv.index("-p") + 1].startswith("--"), \
        "a prompt operand after -p counts against the 32,767-char argv limit"


def test_the_prompt_reaches_the_cli_on_stdin(monkeypatch):
    """Not in argv is only half of it -- it still has to arrive."""
    import subprocess

    seen = {}

    class Done:
        returncode = 0
        stdout = '{"result": "fine"}'
        stderr = ""

    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, input=kw.get("input"))
        return Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(claude_cli, "_trace", lambda *a, **k: None)

    ok, out = claude_cli._invoke(["claude", "-p"], "x" * 40000, "t", 1500)

    assert ok and out == "fine"
    assert seen["input"] == "x" * 40000, "the prompt must be fed on stdin"
    assert "x" * 40000 not in seen["cmd"]
