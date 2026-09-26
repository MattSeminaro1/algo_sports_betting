"""The fence is the only thing between an unattended agent and main.

Four of the five agents run with `--dangerously-skip-permissions`, because
patching a failing job means editing whatever turns out to be broken and no
up-front allowlist can predict that. So the check happens on the way OUT: the
agent works freely and every file it touched is examined before anything is
kept.

If these tests are wrong, the fence is decorative and an agent can rewrite the
payout table overnight -- the file whose last error overstated every expected
value in the system.
"""

import ast
import textwrap

import pytest

from agents import fence
from agents.registry import AGENTS


# ------------------------------------------------------- the protected files

# THE RULE: agents may change what the system SEES; only a human changes what
# it JUDGES. Each of these decides what a bet is worth and each has already
# been wrong in a way that looked like an improvement.
@pytest.mark.parametrize("path", [
    "batch_pickem/payouts.py",
    "shared/devig.py",
    "shared/correlations.py",
    "shared/boardedge.py",
    "phx/board_live/lib/board_live/recommendations/tier_prob.ex",
    "phx/board_live/lib/board_live/recommendations/consensus.ex",
    "config.local.json",
    "data/board.db",
    ".github/workflows/ci.yml",
])
def test_judgment_and_secrets_are_refused_for_everyone(path):
    """Even an agent whose own scope would allow the directory."""
    bad = fence.check_scope([path], allow=("**",))

    assert bad, f"{path} was allowed through"
    assert "protected" in bad[0]


def test_deny_beats_a_permissive_scope():
    """`shared/**` must not become a way to reach shared/devig.py."""
    bad = fence.check_scope(["shared/devig.py"], allow=("shared/**",))

    assert bad


def test_a_file_outside_scope_is_refused():
    bad = fence.check_scope(["phx/board_live/mix.exs"], allow=("run/**",))

    assert bad and "outside this agent's scope" in bad[0]


def test_a_file_inside_scope_passes():
    assert fence.check_scope(["run/digest.py"], allow=("run/**",)) == []


def test_every_write_agent_declares_a_scope():
    """An empty allowlist means 'anything', which is not a fence."""
    for name, a in AGENTS.items():
        if a.writes_code and not a.module:
            assert a.writes, f"{name} may write code with no declared scope"


def test_no_agent_claims_a_protected_path():
    """A scope that overlaps DENY_ALWAYS is a brief nobody can satisfy."""
    for name, a in AGENTS.items():
        for denied in fence.DENY_ALWAYS:
            if denied in a.writes:
                pytest.fail(f"{name} claims the protected path {denied}")


# --------------------------------------------------------- the docs-only gate

def _ast_equal(before: str, after: str) -> bool:
    """What is_docs_only does, minus the git plumbing, so the RULE is tested
    directly rather than through a repository."""
    a = fence._strip_docstrings(ast.parse(textwrap.dedent(before)))
    b = fence._strip_docstrings(ast.parse(textwrap.dedent(after)))
    return ast.dump(a) == ast.dump(b)


def test_changing_a_docstring_is_documentation():
    assert _ast_equal(
        '''
        def f(x):
            """Old wording."""
            return x + 1
        ''',
        '''
        def f(x):
            """New and much better wording, explaining why +1."""
            return x + 1
        ''')


def test_changing_a_comment_is_documentation():
    """Comments are absent from an AST entirely, so they cost nothing."""
    assert _ast_equal(
        """
        def f(x):
            # old note
            return x + 1
        """,
        """
        def f(x):
            # a much longer note explaining the off-by-one this prevents
            return x + 1
        """)


def test_adding_a_docstring_where_there_was_none_is_documentation():
    assert _ast_equal(
        """
        def f(x):
            return x + 1
        """,
        '''
        def f(x):
            """Now documented."""
            return x + 1
        ''')


def test_a_docstring_only_function_does_not_break_the_comparison():
    """Stripping the docstring would leave an empty body, which is not valid
    Python -- `pass` has to be substituted or ast.dump raises."""
    assert _ast_equal(
        '''
        def f():
            """Only a docstring."""
        ''',
        '''
        def f():
            """A different docstring."""
        ''')


# THE CASES THAT MUST FAIL. A writer that can slip a logic change past this is
# a writer with full write access to the repository.
@pytest.mark.parametrize("before,after,why", [
    ("def f(x):\n    return x + 1\n",
     "def f(x):\n    return x - 1\n", "an operator changed"),
    ("def f(x):\n    return x\n",
     "def f(x):\n    return y\n", "a name changed"),
    ("def f(x):\n    return x\n",
     "def f(x):\n    return x\n\ndef g():\n    pass\n", "a function was added"),
    ("THRESHOLD = 0.55\n", "THRESHOLD = 0.50\n", "a constant changed"),
    ("def f(a, b):\n    return a\n",
     "def f(b, a):\n    return a\n", "the signature changed"),
])
def test_a_code_change_is_not_documentation(before, after, why):
    assert not _ast_equal(before, after), why


def test_markdown_is_always_documentation():
    ok, _ = fence.is_docs_only("README.md")

    assert ok


@pytest.mark.parametrize("path", [
    "phx/board_live/lib/board_live_web/live/dashboard_live.ex",
    "install_tasks.ps1",
    "run_daily.cmd",
])
def test_what_cannot_be_verified_is_refused(path):
    """No Elixir or shell parser here, so prose in those cannot be proved.

    This is a real limitation and the writer's brief says so: it REPORTS drift
    in dashboard_live.ex rather than patching it. Refusing is the only honest
    answer -- allowing it would mean the docs agent could edit UI logic.
    """
    ok, why = fence.is_docs_only(path)

    assert not ok
    assert "cannot verify" in why


# ------------------------------------------------------------- scope parsing

def test_a_renamed_file_is_judged_by_its_destination(monkeypatch):
    """`git status` reports a rename as "old -> new"; the new path is what
    actually landed, and parsing the pair as one string would match nothing."""
    class R:
        stdout = 'R  run/old.py -> shared/devig.py\n'

    monkeypatch.setattr(fence, "git", lambda *a, **k: R())

    assert fence.changed_paths() == ["shared/devig.py"]
    assert fence.check_scope(fence.changed_paths(), allow=("**",))


def test_an_untracked_file_is_still_a_change(monkeypatch):
    """Solving a problem by ADDING a module is still changing the system."""
    class R:
        stdout = "?? shared/sneaky.py\n"

    monkeypatch.setattr(fence, "git", lambda *a, **k: R())

    assert fence.changed_paths() == ["shared/sneaky.py"]


def test_windows_separators_are_normalised(monkeypatch):
    """Patterns are posix; git on Windows can report either."""
    class R:
        stdout = " M run\\digest.py\n"

    monkeypatch.setattr(fence, "git", lambda *a, **k: R())

    assert fence.changed_paths() == ["run/digest.py"]
