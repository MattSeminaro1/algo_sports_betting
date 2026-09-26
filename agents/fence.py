"""What an agent is allowed to have changed, checked AFTER it changes it.

WHY POST-HOC AND NOT UP FRONT. An agent that writes code runs with
`--dangerously-skip-permissions`, because patching a failing job means editing
whatever turns out to be broken and no up-front allowlist can predict that.
So the fence is not on the keyboard, it is on the commit: the agent works
freely, and then every file it touched is checked before anything is kept. A
patch that reached outside its remit is reverted whole and parked on a branch,
exactly as a patch that fails the tests already is.

That ordering is what makes wide autonomy defensible. The agent cannot be
stopped from trying; it can be stopped from LANDING.

THE RULE THIS ENFORCES is the repo's own, from agents/README.md:

    Agents may change what the system SEES. Only a human changes what it
    JUDGES.

Ingestion, coverage, plumbing, jobs and docs have oracles -- exit codes, a test
suite, a coverage count -- so an agent's work there can be checked. Pricing,
devigging, payouts, tiers and correlation do not: a wrong change looks exactly
like an improvement, and this archive has produced four separate examples of a
metric moving without reality moving. DENY_ALWAYS below is that list, and it
applies to every agent regardless of what its own scope says.

THE DOCS-ONLY CHECK is the same idea taken further. The technical writer may
edit prose inside Python without being able to edit Python: parse the file
before and after, strip every docstring, and compare the syntax trees. Comments
never appear in an AST at all, so comment edits pass for free; docstrings are
nodes, so they are removed deliberately. If what remains differs by so much as
a renamed variable, it was not a documentation change.
"""

from __future__ import annotations

import ast
import fnmatch
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GIT = ROOT / ".tools" / "mingit" / "cmd" / "git.exe"

# NO AGENT MAY TOUCH THESE, whatever its own scope allows. Every one of them
# decides what a bet is WORTH, and every one has already been wrong in a way
# that looked like an improvement:
#
#   payouts.py        quoted 3-picks at 6.0x while the app paid 5.5x, so every
#                     EV in the system was overstated
#   devig.py          the ranking rule maximised edge by selecting the
#                     worst-quality book
#   correlations.py   pair lifts looked strong and replicated at r=0.027
#   tier_prob.ex      the goblin/demon split that decides what gets bet
#
# A test suite cannot catch any of that. A human reading the diff can.
DENY_ALWAYS = (
    "batch_pickem/payouts.py",
    "batch_pickem/corr_bets.py",
    "batch_pickem/corr_providers.py",
    "shared/devig.py",
    "shared/correlations.py",
    "shared/boardedge.py",
    "shared/alerts.py",
    "phx/board_live/lib/board_live/recommendations/payouts.ex",
    "phx/board_live/lib/board_live/recommendations/tier_prob.ex",
    "phx/board_live/lib/board_live/recommendations/consensus.ex",
    "phx/board_live/lib/board_live/recommendations/correlation.ex",
    "phx/board_live/lib/board_live/recommendations/correlations.ex",
    "phx/board_live/lib/board_live/recommendations/parlay_builder.ex",
    # Secrets and the archive itself. Neither is code and neither is
    # recoverable from a bad edit.
    "config.local.json",
    "data/board.db",
    ".github/workflows/*",
)


def git(*args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    exe = str(GIT) if GIT.exists() else "git"
    return subprocess.run([exe, *args], cwd=ROOT, capture_output=True,
                          text=True, timeout=timeout)


def changed_paths() -> list[str]:
    """Every path the working tree differs from HEAD by, repo-relative posix.

    Includes untracked files (`--porcelain` reports them as `??`), because an
    agent that solves a problem by adding a new module has still changed the
    system, and a scope check that only looked at edits would wave it through.
    """
    out = git("status", "--porcelain").stdout.splitlines()
    paths: list[str] = []
    for line in out:
        if not line.strip():
            continue
        p = line[3:].strip().strip('"')
        # Renames arrive as "old -> new"; the destination is what landed.
        if " -> " in p:
            p = p.split(" -> ", 1)[1]
        paths.append(p.replace("\\", "/"))
    return paths


def _matches(path: str, patterns) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in patterns)


def check_scope(paths: list[str], allow: tuple[str, ...],
                deny: tuple[str, ...] = ()) -> list[str]:
    """Paths this agent had no business touching. Empty means clean.

    Deny beats allow, always. An agent whose scope is `shared/**` still cannot
    edit shared/devig.py, because the deny list is about what CANNOT BE
    CHECKED rather than about which directory something lives in.
    """
    bad = []
    for p in paths:
        if _matches(p, DENY_ALWAYS) or _matches(p, deny):
            bad.append(f"{p} (protected: judgment or secrets)")
        elif allow and not _matches(p, allow):
            bad.append(f"{p} (outside this agent's scope)")
    return bad


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    """Remove every docstring node, in place, and return the tree."""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            # A function whose ONLY statement is a docstring would become an
            # empty body, which is not valid Python and would crash ast.dump
            # on a later pass. `pass` keeps the tree well-formed and compares
            # equal to the same substitution on the other side.
            node.body = body[1:] or [ast.Pass()]
    return tree


def is_docs_only(path: str) -> tuple[bool, str]:
    """Did this change touch only comments, docstrings or prose?

    Markdown and text are prose by definition. Python is decided by comparing
    syntax trees with docstrings stripped -- comments are absent from an AST
    to begin with, so they cost nothing to allow.

    ANYTHING ELSE IS NOT DOCS-ONLY, and that is a real limitation rather than
    an oversight: there is no Elixir parser here, so the Docs tab in
    dashboard_live.ex -- the one place this repo has repeatedly suffered doc
    drift -- cannot be safely auto-edited. The writer reports that drift
    instead of patching it. Extracting that panel into a file that is only
    prose would make it writable, which is a backlog item, not a hack to do
    inline.
    """
    if path.endswith((".md", ".txt", ".rst")):
        return True, ""
    if not path.endswith(".py"):
        return False, f"{path}: not prose and not Python; cannot verify"

    head = git("show", f"HEAD:{path}")
    if head.returncode != 0:
        return False, f"{path}: new file, so it is not a documentation edit"
    now_path = ROOT / path
    if not now_path.exists():
        return False, f"{path}: deleted; a deletion is not a documentation edit"

    try:
        before = _strip_docstrings(ast.parse(head.stdout))
        after = _strip_docstrings(
            ast.parse(now_path.read_text(encoding="utf-8")))
    except SyntaxError as e:
        return False, f"{path}: does not parse ({e})"

    if ast.dump(before) == ast.dump(after):
        return True, ""
    return False, f"{path}: the code changed, not just the documentation"


def check_docs_only(paths: list[str]) -> list[str]:
    """Which of these changes were not purely documentation."""
    bad = []
    for p in paths:
        ok, why = is_docs_only(p)
        if not ok:
            bad.append(why)
    return bad


def park(branch: str, reason: str) -> str:
    """Preserve a rejected patch on a branch and restore main.

    THE WORK IS NOT THROWN AWAY. A patch that overreached is often nearly
    right, and the diff is the most useful evidence about what the agent was
    thinking -- far better than its own summary of it. But it must not be
    inherited by the next scheduled run, so main goes back to where it was.
    """
    git("checkout", "-b", branch)
    git("add", "-A")
    git("commit", "-m", f"[parked] {reason}\n\nRejected by agents/fence.py. "
                        f"NOT reviewed, NOT merged, NOT tested clean.")
    git("checkout", "-")
    git("reset", "--hard", "HEAD")
    git("clean", "-fd")
    return branch
