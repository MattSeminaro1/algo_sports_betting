"""The agents must work when launched by a SERVICE, not just from a shell.

The Agents tab shells out to `python -m agents`, and board_live runs as a
Windows service under LocalSystem. In that context:

    Path.home()  ->  C:\\Windows\\system32\\config\\systemprofile
    machine PATH ->  no ~/.local/bin, so shutil.which("claude") is None

so the first ask from the UI failed with "claude CLI not found" while the same
command worked perfectly in a terminal. THIS CLASS OF BUG IS INVISIBLE
INTERACTIVELY, which is why these tests set the environment explicitly instead
of trusting the one they inherit.

The second half is the one that would have made a PATH-only fix look right and
still fail: the CLI keeps its OAuth token in ~/.claude.json, so pointed at the
systemprofile directory it launches and then reports itself unauthenticated.
"""

import os
from pathlib import Path

import pytest

from agents import claude_cli


@pytest.fixture
def as_localsystem(monkeypatch, tmp_path):
    """Exactly what the service sees: a systemprofile home and machine PATH."""
    fake_profile = tmp_path / "systemprofile"
    fake_profile.mkdir()
    monkeypatch.setenv("USERPROFILE", str(fake_profile))
    monkeypatch.setenv("HOME", str(fake_profile))
    monkeypatch.setenv("PATH", r"C:\Windows\system32;C:\Windows")
    monkeypatch.delenv("CLAUDE_CLI", raising=False)
    monkeypatch.delenv("CLAUDE_HOME", raising=False)
    return fake_profile


def test_the_profile_is_found_even_when_home_is_systemprofile(as_localsystem):
    """Derived from where the repo sits, which is true whoever runs it."""
    home = claude_cli.owner_home()

    assert home is not None, "no profile found; the service path is broken"
    assert home != as_localsystem
    assert (home / ".claude.json").exists() or \
        (home / ".local" / "bin" / "claude.exe").exists()


def test_the_cli_is_found_with_a_machine_only_path(as_localsystem):
    found = claude_cli.find_cli()

    assert found, "the CLI was not found under a service-like environment"
    assert Path(found).exists()


def test_the_subprocess_env_points_at_the_real_profile(as_localsystem):
    """Finding the exe is not enough -- the OAuth token lives in the profile."""
    env = claude_cli.cli_env()

    assert env["HOME"] != str(as_localsystem)
    assert env["USERPROFILE"] == env["HOME"]
    # And the per-user bin is reachable for anything the CLI itself shells to.
    assert ".local" in env["PATH"]


def test_both_home_and_userprofile_are_set(as_localsystem):
    """Python resolves Path.home() from USERPROFILE on Windows; the CLI is a
    Node program that honours HOME. Setting one and not the other fixes half
    the problem and leaves a confusing remainder."""
    env = claude_cli.cli_env()

    assert env.get("HOME")
    assert env.get("USERPROFILE")


# ------------------------------------------------------------- the overrides

def test_an_explicit_cli_override_wins(monkeypatch, tmp_path):
    exe = tmp_path / "claude.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CLI", str(exe))

    assert claude_cli.find_cli() == str(exe)


def test_an_override_pointing_at_nothing_is_ignored(monkeypatch):
    """A stale override must fall through to discovery rather than reporting
    'not found' on a box where the CLI is installed."""
    monkeypatch.setenv("CLAUDE_CLI", r"C:\nope\claude.exe")

    assert claude_cli.find_cli() is not None


def test_an_explicit_home_override_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_HOME", str(tmp_path))

    assert claude_cli.owner_home() == tmp_path


def test_a_repo_outside_any_profile_returns_none(monkeypatch, tmp_path):
    """Better to say 'not found' than to confidently name a wrong profile.

    A checkout at C:\\opt\\thing has no profile above it, and guessing one from
    the path shape would produce a plausible-looking wrong answer.

    NOT `tmp_path` FOR THE REPO ROOT: pytest puts it under the user's own
    AppData, so walking up from there finds the real profile -- correctly, which
    is why the first version of this test failed. The root has to be somewhere
    genuinely outside any profile for the negative case to mean anything.
    """
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_HOME", raising=False)
    monkeypatch.setattr(claude_cli, "ROOT", Path(r"C:\opt\somewhere\repo"))

    assert claude_cli.owner_home() is None


def test_the_privileged_path_uses_the_same_environment():
    """Both profiles run through _invoke, so neither can be left behind with a
    broken environment while the other works."""
    import inspect

    src = inspect.getsource(claude_cli._invoke)

    assert "cli_env()" in src, "_invoke does not use the corrected environment"
