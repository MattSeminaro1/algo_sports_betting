"""Two <script> tags on one page share ONE global lexical scope.

So if shell.js declares `const pct` and perf.js declares `const pct`, the
second file throws

    SyntaxError: Identifier 'pct' has already been declared

and does not evaluate AT ALL. render() is never defined, the 60-second tick
never fires, and #root keeps whatever the HTML shipped -- "loading...". The
page looks hung. Nothing appears in any log, because the failure is in the
browser and the server answered every request correctly.

That is exactly what happened to /performance: iteration 2 added a signed
`const pct` to perf.js next to shell.js's unsigned one, and the endpoint was
verified on every iteration afterwards while the page it fed rendered nothing.

`node --check` does not catch this -- each file parses fine alone. The clash
only exists once they share a scope.
"""

import pathlib
import re

import pytest

STATIC = pathlib.Path(__file__).resolve().parents[1] / "prediction" / "static"

# Top-level declarations only: no leading whitespace means module scope in a
# classic script. An indented `const` is inside a function and cannot clash.
_DECL = re.compile(r"^(?:const|let|var|function|class)\s+([A-Za-z_$][\w$]*)",
                   re.M)
_SCRIPT = re.compile(r'<script\s+src="/static/([^"]+)"', re.I)


def pages():
    for html in sorted(STATIC.glob("*.html")):
        scripts = _SCRIPT.findall(html.read_text(encoding="utf-8"))
        if len(scripts) > 1:
            yield html.name, scripts


def declarations(script: str) -> set[str]:
    path = STATIC / script
    if not path.exists():
        return set()
    return set(_DECL.findall(path.read_text(encoding="utf-8")))


def test_there_are_pages_with_multiple_scripts():
    """If this fails the test below is vacuously passing."""
    assert list(pages())


@pytest.mark.parametrize("page,scripts",
                         list(pages()), ids=[p for p, _ in pages()])
def test_no_two_scripts_on_a_page_declare_the_same_name(page, scripts):
    seen: dict[str, str] = {}
    clashes = []
    for script in scripts:
        for name in sorted(declarations(script)):
            if name in seen:
                clashes.append(f"{name} in both {seen[name]} and {script}")
            else:
                seen[name] = script
    assert not clashes, (
        f"{page} loads scripts with clashing top-level declarations -- the "
        f"LATER file will not evaluate at all: " + "; ".join(clashes))


@pytest.mark.parametrize("page,scripts",
                         list(pages()), ids=[p for p, _ in pages()])
def test_every_script_a_page_loads_exists(page, scripts):
    for script in scripts:
        assert (STATIC / script).exists(), f"{page} loads missing {script}"


def test_shell_helpers_are_null_safe():
    """`null >= 0` is TRUE in JavaScript.

    Without a guard, sgn(null) renders "+0.0%" -- a missing number shown as a
    real one, on a page about money.
    """
    src = (STATIC / "shell.js").read_text(encoding="utf-8")
    for helper in ("pct", "sgn", "money", "am"):
        line = next((l for l in src.splitlines()
                     if l.startswith(f"const {helper} =")), None)
        assert line, f"shell.js no longer defines {helper}"
        assert "==null" in line.replace(" ", ""), (
            f"shell.js {helper}() does not guard null")
