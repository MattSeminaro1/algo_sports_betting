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

# NO AGENT MAY TOUCH THESE, whatever its own scope allows.
#
# THE PRICING FILES ARE NO LONGER ON THIS LIST. They were, and the repo owner
# removed the boundary deliberately on 2026-09-29 after it had blocked two
# requested changes. What remains is a narrower and different claim: these are
# not judgment, they are things an edit cannot be UNDONE from.
#
#   config.local.json   live API keys and the ntfy command secret. An agent that
#                       can edit it can commit it, and a key in a pushed commit
#                       is a key to rotate, not a diff to revert.
#   data/board.db       the archive. 137,728 graded legs that money cannot
#                       recreate -- there is no rerun that brings back a season.
#   .github/workflows/* the test gate itself. An agent that can edit CI can
#                       switch off the thing that proves its own patch works,
#                       which makes every other rail here decorative.
#
# None of those is a pricing decision and none is what was asked to go.
DENY_ALWAYS = (
    "config.local.json",
    "data/board.db",
    ".github/workflows/*",
)

# THE OLD DENY LIST, KEPT AS A WATCH LIST. Every file here decides what a bet is
# WORTH, and every one has already been wrong in a way that looked like an
# improvement:
#
#   payouts.py        quoted 3-picks at 6.0x while the app paid 5.5x, so every
#                     EV in the system was overstated
#   devig.py          the ranking rule maximised edge by selecting the
#                     worst-quality book
#   correlations.py   pair lifts looked strong and replicated at r = 0.027
#   corr_providers.py WNBA teammate lift read 1.66x; pooled it is 0.998x, and
#                     the code was SELECTING the maximum of a noise distribution
#   tier_prob.ex      the goblin/demon split that decides what gets bet
#
# A TEST SUITE CANNOT CATCH ANY OF THAT, which is exactly why the boundary
# existed and exactly what changes now that it is gone: for these files the
# green suite is not evidence. So the replacement is not a gate, it is a
# SIGNAL -- agents/runner.py pushes the commit id and the file list to the
# operator's phone the moment such a patch lands, because the only working check
# on a pricing change is a human reading the diff, and that only happens if they
# are told there is one. Same reasoning as run/coverage_audit.py putting its sha
# in a notification rather than relying on anyone checking git log.
PRICING_PATHS = (
    "batch_pickem/payouts.py",
    "batch_pickem/corr_bets.py",
    "batch_pickem/corr_providers.py",
    "shared/devig.py",
    "shared/correlations.py",
    "shared/boardedge.py",
    "shared/alerts.py",
    "phx/board_live/lib/board_live/recommendations/*.ex",
)


def pricing_touched(paths) -> list[str]:
    """Which of these change what a bet is worth. See PRICING_PATHS."""
    return [p for p in paths if _matches(p, PRICING_PATHS)]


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
    """fnmatch, but `**/` may match ZERO directories as well as several.

    Plain fnmatch reads `**/*.md` as "something, then a slash, then *.md", so
    it matches docs/PIPELINE.md and NOT README.md. The first live run of the
    writer was rejected for exactly that: it edited CLAUDE.md and README.md at
    the repository root, entirely within its remit, and the fence called them
    out of scope.

    A scope check that is wrong in the REFUSING direction is not the safe kind
    of wrong. It trains you to override the fence, and an override habit is how
    the fence stops meaning anything -- so this is a correctness fix, not a
    convenience one.
    """
    for pat in patterns:
        if fnmatch.fnmatch(path, pat):
            return True
        # `**/x` should also match a root-level `x`.
        if pat.startswith("**/") and fnmatch.fnmatch(path, pat[3:]):
            return True
    return False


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


def strip_sql_comments(sql: str) -> str:
    """Remove SQL line comments, respecting quoted literals.

    WHY THIS EXISTS. shared/views.py is the most documentation-dense file in
    the repo and almost all of it is SQL inside Python string constants. At the
    AST level a string is a string, so the docs-only check refused a writer
    patch that only touched `--` comment lines -- correctly, because it could
    not tell an explanatory note from `WHERE tier = 'demon'`.

    Normalising both sides by removing what SQL itself treats as a comment
    makes that distinction exact rather than guessed: anything after `--` has
    no effect on the query, so allowing it to differ cannot change behaviour.

    THE QUOTE TRACKING IS THE WHOLE POINT and is not decoration. A naive
    `line.split('--')` would also truncate inside a literal, so

        WHERE name = 'x--y'   and   WHERE name = 'x--z'

    would normalise to the same text and a real predicate change would pass as
    a comment edit. Scanning for the quote state first closes that. SQL escapes
    a quote by doubling it, which this handles by simply toggling twice.
    """
    out = []
    for line in sql.split("\n"):
        in_quote = False
        cut = None
        i = 0
        while i < len(line):
            c = line[i]
            if c == "'":
                in_quote = not in_quote
            elif not in_quote and c == "-" and line[i + 1:i + 2] == "-":
                cut = i
                break
            i += 1
        out.append(line[:cut].rstrip() if cut is not None else line.rstrip())
    # BLANK LINES GO TOO, and this is required rather than tidy. A comment-only
    # line becomes an empty line once its comment is removed, so ADDING a line
    # of explanation changes the blank-line count and the two strings still
    # compare unequal -- which is precisely the patch this is meant to admit.
    # Whitespace between SQL tokens carries no meaning, so dropping it cannot
    # hide a change in what the query does.
    return "\n".join(ln for ln in out if ln.strip())


def _normalise_strings(tree: ast.AST) -> ast.AST:
    """Strip SQL comments out of every string constant, in place.

    Applied to BOTH sides of the comparison, so it can only ever make two
    trees compare equal -- never unequal. The cost of being wrong about
    whether a given string is SQL is therefore bounded to allowing a prose
    change inside a string that merely contains `--`.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "--" in node.value:
                node.value = strip_sql_comments(node.value)
    return tree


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
        before = _normalise_strings(_strip_docstrings(ast.parse(head.stdout)))
        after = _normalise_strings(_strip_docstrings(
            ast.parse(now_path.read_text(encoding="utf-8"))))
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


def park(branch: str, reason: str, paths: list[str] | None = None) -> str:
    """Preserve a rejected patch on a branch and restore only what it touched.

    THE WORK IS NOT THROWN AWAY. A patch that overreached is often nearly
    right, and the diff is better evidence of what the agent was thinking than
    its own summary of it. But it must not be inherited by the next scheduled
    run, so those files go back to where they were.

    `paths` IS NOT OPTIONAL IN PRACTICE, and the reason is a hole this had on
    its first live run. It was `git add -A` followed by `reset --hard` and
    `clean -fd` -- which reverts the whole working tree, not the agent's part
    of it. A human editing a different file while the agent ran had that work
    committed onto the rejection branch and wiped from main. It happened
    within an hour of the code existing, to the very file being read here.

    The runner refuses to START on a dirty tree, which is necessary and not
    sufficient: it says nothing about what appears DURING a run that takes
    twenty minutes. So the restore is surgical -- only paths the agent changed
    are reverted, and anything else in the tree is left exactly alone.
    """
    git("checkout", "-b", branch)
    if paths:
        git("add", "--", *paths)
    else:
        # No list: fall back to everything, and say so on the branch, because
        # this is the case that can swallow someone else's work.
        git("add", "-A")
        reason += " [whole-tree fallback: caller passed no path list]"
    git("commit", "-m", f"[parked] {reason}\n\nRejected by agents/fence.py. "
                        f"NOT reviewed, NOT merged, NOT tested clean.")
    git("checkout", "-")

    if paths:
        for p in paths:
            # Tracked files go back to HEAD; files the agent CREATED have no
            # HEAD version, so `checkout` fails and the file is removed. Doing
            # it per path rather than with `clean -fd` means an untracked file
            # somebody else left in the tree survives.
            if git("checkout", "HEAD", "--", p).returncode != 0:
                (ROOT / p).unlink(missing_ok=True)
    else:
        git("reset", "--hard", "HEAD")
        git("clean", "-fd")
    return branch
