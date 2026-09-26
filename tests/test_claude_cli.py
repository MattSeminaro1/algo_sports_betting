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
    return claude_cli.build_command("q", "claude.exe", tmp_path / "mcp.json")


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
