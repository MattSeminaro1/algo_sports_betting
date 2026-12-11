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
    """The service's environment, with a SYNTHETIC profile to find.

    Builds the profile rather than relying on the real one. The first version of
    these tests asserted against this machine's actual ~/.local/bin/claude.exe,
    so they passed here and failed on CI -- where no CLI is installed and None is
    the correct answer. That tested the box, not the lookup.

    Layout, mirroring a real install:

        <tmp>/home/.claude.json          the OAuth token's marker file
        <tmp>/home/.local/bin/claude     the executable (both names, so this
        <tmp>/home/.local/bin/claude.exe runs on Linux CI and on Windows)
        <tmp>/home/repo/                 ROOT, i.e. where the checkout sits

    Then USERPROFILE points at a systemprofile directory, exactly as LocalSystem
    sees it, and PATH carries nothing useful.
    """
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".claude.json").write_text("{}", encoding="utf-8")
    for name in ("claude", "claude.exe"):
        exe = home / ".local" / "bin" / name
        exe.write_text("", encoding="utf-8")
        exe.chmod(0o755)
    repo = home / "repo"
    repo.mkdir()

    systemprofile = tmp_path / "systemprofile"
    systemprofile.mkdir()
    monkeypatch.setenv("USERPROFILE", str(systemprofile))
    monkeypatch.setenv("HOME", str(systemprofile))
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", r"C:\Windows"]))
    monkeypatch.delenv("CLAUDE_CLI", raising=False)
    monkeypatch.delenv("CLAUDE_HOME", raising=False)
    monkeypatch.setattr(claude_cli, "ROOT", repo)
    return {"home": home, "systemprofile": systemprofile, "repo": repo}


def test_the_profile_is_found_even_when_home_is_systemprofile(as_localsystem):
    """Derived from where the repo sits, which holds whoever runs the process."""
    home = claude_cli.owner_home()

    assert home == as_localsystem["home"], \
        "the profile was not found by walking up from the repository"
    assert home != as_localsystem["systemprofile"]


def test_the_cli_is_found_with_a_machine_only_path(as_localsystem):
    """shutil.which finds nothing, so this can only come from the profile."""
    found = claude_cli.find_cli()

    assert found, "the CLI was not found under a service-like environment"
    assert Path(found).exists()
    assert str(as_localsystem["home"]) in found


def test_the_subprocess_env_points_at_the_real_profile(as_localsystem):
    """Finding the exe is not enough -- the OAuth token lives in the profile."""
    env = claude_cli.cli_env()

    assert env["HOME"] == str(as_localsystem["home"])
    assert env["HOME"] != str(as_localsystem["systemprofile"])
    assert env["USERPROFILE"] == env["HOME"]
    # And the per-user bin is reachable for anything the CLI itself shells to.
    assert str(as_localsystem["home"] / ".local" / "bin") in env["PATH"]
    # The token the CLI will actually look for is reachable from that HOME.
    assert (Path(env["HOME"]) / ".claude.json").exists()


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


def test_an_override_pointing_at_nothing_is_ignored(as_localsystem, monkeypatch):
    """A stale override must fall through to discovery rather than reporting
    'not found' on a box where the CLI is installed.

    Uses the synthetic profile, so this asserts the fall-through rather than
    whether a CLI happens to exist on the machine running the tests.
    """
    monkeypatch.setenv("CLAUDE_CLI", str(as_localsystem["home"] / "nope.exe"))

    found = claude_cli.find_cli()

    assert found is not None
    assert "nope" not in found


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
