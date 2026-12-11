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

# WHAT REMAINS DENIED IS NOT JUDGMENT -- it is what an edit cannot be undone
# from. The pricing boundary was removed deliberately on 2026-09-29; these three
# are a different claim and stayed.
@pytest.mark.parametrize("path,why", [
    ("config.local.json", "live API keys; a pushed key is rotated, not reverted"),
    ("data/board.db", "137,728 graded legs no rerun brings back"),
    (".github/workflows/ci.yml", "the test gate every other rail depends on"),
])
def test_the_unrecoverable_paths_are_refused_for_everyone(path, why):
    """Even an agent whose own scope would allow the directory."""
    bad = fence.check_scope([path], allow=("**",))

    assert bad, f"{path} was allowed through: {why}"
    assert "protected" in bad[0]


# THE PRICING FILES ARE ALLOWED NOW, and these two tests are meant to be read
# together: allowed, and never silent. If the first passes while the second
# fails, the boundary was removed and nothing replaced it.
@pytest.mark.parametrize("path", [
    "batch_pickem/payouts.py",
    "batch_pickem/corr_providers.py",
    "shared/devig.py",
    "shared/correlations.py",
    "shared/boardedge.py",
    "phx/board_live/lib/board_live/recommendations/tier_prob.ex",
    "phx/board_live/lib/board_live/recommendations/consensus.ex",
])
def test_pricing_is_allowed_but_watched(path):
    assert fence.check_scope([path], allow=("**",)) == [], \
        "the pricing boundary is back; it was removed deliberately"
    assert fence.pricing_touched([path]) == [path], \
        f"{path} changes what a bet is worth and would land UNANNOUNCED"


def test_ordinary_files_are_not_flagged_as_pricing():
    """A watch list that matches everything tells you nothing."""
    assert fence.pricing_touched(
        ["run/digest.py", "shared/feeds/espn.py", "README.md",
         "phx/board_live/lib/board_live/matching/matcher.ex"]) == []


def test_deny_beats_a_permissive_scope():
    """`**` must not become a way to reach the secrets file."""
    bad = fence.check_scope(["config.local.json"], allow=("**",))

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


# ------------------------------------- a brief that the fence forbids is a bug
#
# TWICE IN ONE WEEK an agent was rejected for doing what its own instructions
# required, and each time the rejection cost ~$5 of model time and left a tree
# dirty enough to decline every agent behind it -- thirteen declined runs in the
# three days to 2026-10-11, from two patches.
#
#   * `sre` -- CLAUDE.md's first rule mandates updating every place describing a
#     change in the SAME commit, and `docs/**` was not in its scope. Granted
#     2026-10-07 (3c21d0b).
#   * `streaming` -- `tests/**` is the PYTHON test directory, and this project's
#     Elixir tests live at phx/board_live/test/**. CLAUDE.md additionally
#     requires the Docs panel and its regression assertion for any change under
#     lib/board_live/**. Its 2026-10-10 patch was correct and 4 of its 5 files
#     were violations. Granted 2026-10-11.
#
# Neither was a model failure, and neither would have been caught by any test
# that existed. This is that test: an obligation the house rules impose on an
# agent's work must be inside the scope that judges it.
#
# HAND-MAINTAINED ON PURPOSE. Deriving "what this brief obliges" from prose is
# not something to guess at; naming it is cheap and the list is short.
OBLIGED = {
    # agent: (a path its work obliges, why the house rules oblige it)
    "sre": [
        ("docs/ANALYTICS.md", "CLAUDE.md: update every place describing a change"),
    ],
    "streaming": [
        ("phx/board_live/test/board_live/matching/market_map_test.exs",
         "an Elixir change needs its Elixir test, which is not under tests/**"),
        ("phx/board_live/lib/board_live_web/live/docs_panel.ex",
         "CLAUDE.md: the Docs tab describes lib/board_live/** and drifts"),
        ("phx/board_live/test/board_live_web/live/dashboard_live_test.exs",
         "CLAUDE.md: add the Docs-tab regression assertion in the same commit"),
    ],
}


@pytest.mark.parametrize(
    "agent,path,why",
    [(a, p, w) for a, items in OBLIGED.items() for p, w in items])
def test_an_agent_may_write_what_its_brief_obliges(agent, path, why):
    assert fence.check_scope([path], allow=AGENTS[agent].writes) == [], (
        f"{agent} is required to produce {path} ({why}) and its own fence "
        f"rejects it -- the brief and the scope cannot both be satisfied")


# The widening must not have become a blank cheque. These are the paths the
# split exists to keep out, and `streaming` editing any of them is the failure
# the matching/** comment in registry.py is about.
@pytest.mark.parametrize("path", [
    "phx/board_live/lib/board_live/recommendations/quotes.ex",
    "phx/board_live/lib/board_live_web/live/paper_panel.ex",
    "agents/registry.py",
    "agents/runner.py",
])
def test_streaming_still_cannot_reach_pricing_or_its_own_fence(path):
    assert fence.check_scope([path], allow=AGENTS["streaming"].writes), (
        f"{path} became writable when the Elixir test/docs paths were granted")


def test_the_sre_may_write_the_docs_its_own_house_rule_demands():
    """CLAUDE.md requires a docs update in the SAME commit as the change.

    The fence refused one. 7 of the 16 `sre` runs in the 14 days to 2026-10-07
    were rejected on scope, and the two whose paths survive -- a758e1a and
    92f0836, each of which a human later landed as-is -- were outside scope
    ONLY on markdown under docs/. A brief that mandates a file and a fence that
    reverts it for touching that file cannot both be satisfied, and the agent
    lost ~$5 and left a dirty tree each time it tried.
    """
    assert fence.check_scope(["docs/ANALYTICS.md", "docs/SCHEMA.md"],
                             allow=AGENTS["sre"].writes) == []


def test_the_sre_still_cannot_edit_the_gates_that_judge_it():
    """The other half of 92f0836's rejection, and it does NOT move.

    `agents/runner.py` holds the scope and test gates; `agents/registry.py`
    holds this very allowlist. An agent that may edit either can widen its own
    fence, which is DENY_ALWAYS's argument about .github/workflows one layer in.
    """
    bad = fence.check_scope(["agents/runner.py", "agents/registry.py"],
                            allow=AGENTS["sre"].writes)
    assert len(bad) == 2


def test_widening_to_docs_did_not_widen_anything_else():
    """`docs/**` is markdown and json in one directory, not a second `**`."""
    assert fence.check_scope(["config.local.json"],
                             allow=AGENTS["sre"].writes)
    assert fence.check_scope(["setup.py"], allow=AGENTS["sre"].writes)


def test_no_agent_claims_a_protected_path():
    """A scope that overlaps DENY_ALWAYS is a brief nobody can satisfy."""
    for name, a in AGENTS.items():
        for denied in fence.DENY_ALWAYS:
            if denied in a.writes:
                pytest.fail(f"{name} claims the protected path {denied}")


# A SCOPE CHECK THAT REFUSES WRONGLY IS NOT THE SAFE KIND OF WRONG. The
# writer's first live run edited CLAUDE.md and README.md -- squarely inside its
# remit -- and the fence called both out of scope, because plain fnmatch reads
# `**/*.md` as "something, a slash, then *.md" and a root-level file has no
# slash. Being wrong in this direction trains you to override the fence, and an
# override habit is how a fence stops meaning anything.
@pytest.mark.parametrize("path", ["CLAUDE.md", "README.md", "docs/GUIDE.md",
                                  "agents/README.md"])
def test_a_double_star_pattern_also_matches_the_repository_root(path):
    assert fence.check_scope([path], allow=("**/*.md",)) == []


def test_the_root_fix_did_not_widen_anything_else():
    """`**/*.md` must still refuse a file that is not markdown at all."""
    assert fence.check_scope(["setup.py"], allow=("**/*.md",))
    assert fence.check_scope(["config.local.json"],
                             allow=("**/*.md", "**/*.py"))


# ----------------------------------------------- parking is surgical, not -A

def test_parking_reverts_only_what_the_agent_touched(monkeypatch):
    """It used `git add -A` and `reset --hard`, and inside an hour that
    committed a human's concurrent edit to the rejection branch and wiped it
    from main. The runner refusing to START on a dirty tree says nothing about
    what appears DURING a twenty-minute run."""
    calls = []
    monkeypatch.setattr(fence, "git",
                        lambda *a, **k: calls.append(a) or
                        type("R", (), {"returncode": 0, "stdout": ""})())

    fence.park("agent-rejected/x", "why", ["run/a.py", "run/b.py"])

    assert ("add", "-A") not in calls, "the whole tree was staged"
    assert ("reset", "--hard", "HEAD") not in calls, "the whole tree was reset"
    assert ("clean", "-fd") not in calls, "untracked files were destroyed"
    assert ("add", "--", "run/a.py", "run/b.py") in calls
    assert ("checkout", "HEAD", "--", "run/a.py") in calls


def test_a_file_the_agent_created_is_deleted_not_checked_out(monkeypatch):
    """A new file has no HEAD version, so `git checkout` fails and it has to
    be removed -- but only that file, never a blanket `clean -fd`."""
    removed = []
    monkeypatch.setattr(fence, "git",
                        lambda *a, **k: type("R", (), {
                            "returncode": 1 if a[:1] == ("checkout",)
                            and "HEAD" in a else 0, "stdout": ""})())
    monkeypatch.setattr("pathlib.Path.unlink",
                        lambda self, missing_ok=False: removed.append(self.name))

    fence.park("agent-rejected/x", "why", ["shared/brand_new.py"])

    assert "brand_new.py" in removed


def test_parking_without_a_path_list_says_so_on_the_branch(monkeypatch):
    """The fallback still reverts everything, so it must be labelled."""
    msgs = []
    monkeypatch.setattr(fence, "git",
                        lambda *a, **k: msgs.append(a) or
                        type("R", (), {"returncode": 0, "stdout": ""})())

    fence.park("agent-rejected/x", "why", None)

    commit = [a for a in msgs if a[:1] == ("commit",)][0]
    assert "whole-tree fallback" in commit[-1]


# ------------------------------------------- SQL comments inside a py string

def test_a_sql_comment_change_inside_a_string_is_documentation():
    """shared/views.py is mostly SQL in Python strings, and it is the most
    documentation-dense file here. At the AST level a string is a string, so
    without this the writer can never touch the file that needs it most."""
    s = fence.strip_sql_comments

    assert s("SELECT 1 -- old note") == s("SELECT 1 -- a new, longer note")
    assert s("SELECT 1") == s("-- a freshly added line\nSELECT 1")


def test_a_predicate_hidden_after_a_quote_is_still_caught():
    """The quote tracking is the whole point. A naive split on '--' would
    truncate inside a literal, and `name = 'x--y'` vs `'x--z'` -- a real
    change -- would normalise to the same text and pass as a comment edit."""
    s = fence.strip_sql_comments

    assert s("WHERE name = 'x--y'") != s("WHERE name = 'x--z'")
    assert s("WHERE name = 'x--y'") == "WHERE name = 'x--y'"


@pytest.mark.parametrize("before,after", [
    ("SELECT a, b FROM t", "SELECT a FROM t"),
    ("WHERE tier = 'standard'", "WHERE tier = 'demon'"),
    ("GROUP BY game_id", "GROUP BY player_id"),
])
def test_real_sql_changes_survive_comment_stripping(before, after):
    assert fence.strip_sql_comments(before) != fence.strip_sql_comments(after)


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
        stdout = 'R  run/old.py -> config.local.json\n'

    monkeypatch.setattr(fence, "git", lambda *a, **k: R())

    assert fence.changed_paths() == ["config.local.json"]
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
