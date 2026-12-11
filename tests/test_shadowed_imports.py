"""A module-level import must not be re-imported inside a function.

THE BUG THIS EXISTS FOR, 2026-09-15. batch_pickem/daily.py imports `boardedge`
at module scope. `section_promos` also did `from shared import boardedge`
inside one branch of an if. Python decides local-vs-global per FUNCTION, not
per line, so that one indented import made `boardedge` local to the entire
function -- and the call 37 lines further down, outside that branch, raised:

    UnboundLocalError: cannot access local variable 'boardedge'
    where it is not associated with a value

It is invisible in review (both lines look correct in isolation) and
intermittent at runtime: it only fires on a run where the branch does NOT
execute. The 2026-09-15 run reached it because the MLB model produced a flash
probability, so the measured-fallback branch was skipped for the first time in
days. It died AFTER scraping and pricing the whole board -- the expensive part
done, the report never written.

A static check, because the runtime one is by definition hard to trigger: you
would need the exact branch combination that skips the import and reaches the
use.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("batch_pickem", "prediction", "research", "run", "shared")


def _module_level_names(tree: ast.Module) -> set[str]:
    """Names bound by imports at module scope."""
    out = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name == "*":
                    continue
                out.add(a.asname or a.name.partition(".")[0])
    return out


def _functions(tree: ast.Module):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def _shadowing_imports(tree: ast.Module) -> list[tuple[str, str, int]]:
    """(function, name, lineno) for every CONDITIONAL function-local re-import
    of a name the module already imported at the top.

    Nesting is the whole distinction, and it is not pedantry.

    A lazy import sitting unconditionally in a function's own body is a normal,
    deliberate pattern here -- it defers a slow or circular import -- and it is
    safe, because it always runs before anything below it can use the name.
    prediction/pp_account.py opens two functions that way and neither has ever
    misfired.

    An import nested inside an `if`/`for`/`try` is the opposite: the name is
    local for the entire function either way, but now there is a path that
    reaches the use without ever running the import. That is the daily.py bug,
    and flagging only this shape is what keeps the check worth reading -- one
    that also failed the safe pattern would be turned off within a week.
    """
    top = _module_level_names(tree)
    if not top:
        return []

    bad = []
    for fn in _functions(tree):
        # Direct children of the function body are unconditional; anything
        # deeper is reached only on some paths. Nested defs own their own
        # scope, so they are not descended into here -- _functions already
        # yields them separately.
        def walk(body, *, nested: bool):
            for stmt in body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef,
                                     ast.ClassDef)):
                    continue
                if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                    if not nested:
                        continue
                    for a in stmt.names:
                        if a.name == "*":
                            continue
                        name = a.asname or a.name.partition(".")[0]
                        if name in top:
                            bad.append((fn.name, name, stmt.lineno))
                    continue
                for field in ("body", "orelse", "finalbody"):
                    walk(getattr(stmt, field, []) or [], nested=True)
                for handler in getattr(stmt, "handlers", []) or []:
                    walk(handler.body, nested=True)

        walk(fn.body, nested=False)
    return bad


def _py_files():
    for pkg in PACKAGES:
        yield from sorted((ROOT / pkg).rglob("*.py"))


@pytest.mark.parametrize("path", list(_py_files()), ids=lambda p: p.name)
def test_no_function_reimports_a_module_level_name(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    bad = _shadowing_imports(tree)
    assert not bad, "\n".join(
        f"{path.relative_to(ROOT)}:{line}: {fn}() re-imports '{name}', which "
        f"is already imported at module scope. That makes '{name}' a local for "
        f"the WHOLE function, so any use of it on a path that skips this "
        f"import raises UnboundLocalError."
        for fn, name, line in bad)


# ------------------------------------------- the detector's own regression

BUGGY = '''
from shared import boardedge

def section_promos(p_flash):
    if p_flash is None:
        from shared import boardedge
        measured = boardedge.flash_hit_rate()
    return boardedge.tier_prob("goblin")
'''

SAFE_LAZY = '''
from shared import accountstore

def daily():
    """Deferred on purpose -- unconditional, so always bound."""
    from shared import accountstore
    return accountstore.stats()
'''

SAFE_NESTED_DEF = '''
from shared import boardedge

def outer():
    def inner():
        from shared import boardedge
        return boardedge.x
    return inner
'''


def test_it_catches_the_daily_py_shape():
    """The exact 2026-09-15 bug. A guard that cannot reproduce the failure it
    was written for is decoration."""
    bad = _shadowing_imports(ast.parse(BUGGY))
    assert [(fn, name) for fn, name, _ in bad] == [("section_promos",
                                                    "boardedge")]


def test_it_allows_an_unconditional_lazy_import():
    """pp_account.py's pattern: deliberate, unconditional, always bound."""
    assert _shadowing_imports(ast.parse(SAFE_LAZY)) == []


def test_a_nested_def_has_its_own_scope():
    """The inner function's local is not the outer function's local, so this
    shadows nothing the outer body will reach."""
    assert _shadowing_imports(ast.parse(SAFE_NESTED_DEF)) == []
