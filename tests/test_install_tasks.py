"""install_tasks.ps1 must at least PARSE.

Retiring "algo - stream" on 2026-09-14 deleted its entry from $Tasks and kept
its explanatory comment, which stranded the previous entry's trailing comma:

    @{ ... },          <- comma promising another element
    # a comment
    )                  <- ...which never comes

PowerShell calls that "Missing expression after ','" and refuses the whole
file. Nothing caught it, because nothing runs this installer on a schedule --
you run it when you are adding a task, which is exactly the moment you least
want to be debugging the installer. It sat broken for a day and was found only
while fixing the 2026-09-15 live-feed outage, whose remedy was "register a new
task" and therefore required the one file that would not run.

A parse is a weak assertion deliberately: this cannot register anything in a
test, and mocking Task Scheduler would test the mock. Syntax is the failure
that actually happened, and it is free to check.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install_tasks.ps1"

# The parse happens in PowerShell itself -- the only parser whose opinion
# matters here. Nothing else on the box can tell you whether powershell.exe
# will accept this file.
_PARSE = (
    "$t=$null; $e=$null; "
    "[System.Management.Automation.Language.Parser]::ParseFile("
    "'{path}', [ref]$t, [ref]$e) | Out-Null; "
    "if ($e) {{ $e | ForEach-Object {{ "
    "\"$($_.Extent.StartLineNumber): $($_.Message)\" }}; exit 1 }}; "
    "exit 0"
)


@pytest.mark.skipif(shutil.which("powershell") is None,
                    reason="PowerShell only exists on Windows")
def test_the_installer_parses():
    out = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         _PARSE.format(path=str(SCRIPT).replace("'", "''"))],
        capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, (
        "install_tasks.ps1 does not parse, so no task can be registered or "
        "repaired until it does:\n" + (out.stdout or out.stderr))


def test_the_last_task_entry_has_no_trailing_comma():
    """The specific shape that broke it, asserted without PowerShell so it
    still fails on a machine that cannot run the parse above."""
    text = SCRIPT.read_text(encoding="utf-8")
    for array in ("$Tasks", "$Jobs"):
        body = text.partition(f"{array} = @(")[2]
        # Up to the closing paren that sits alone at the start of a line.
        body = body.partition("\n)")[0]
        meaningful = [ln.strip() for ln in body.splitlines()
                      if ln.strip() and not ln.strip().startswith("#")]
        assert meaningful, f"{array} parsed as empty -- did it get renamed?"
        assert not meaningful[-1].endswith(","), (
            f"{array}'s last element ends with a comma. With comments between "
            f"it and the ')', PowerShell reads that as a promised element that "
            f"never arrives and refuses the file.")
