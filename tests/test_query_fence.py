"""run/query.py is the CLI an agent is handed, so its fence is load-bearing.

agents/tools.py and this module enforce the same rule by the same mechanism,
and they are tested separately on purpose: the hole found on 2026-09-26 existed
in BOTH, and fixing the one that was being reviewed at the time would have left
the other -- the one actually wired to the Claude CLI -- wide open.

What `mode=ro` does not stop:

    VACUUM INTO 'probe2.txt'      wrote 215 MB into the working tree
    ATTACH DATABASE 'w.db' AS w   then INSERT into w.*, all "read-only"
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def run_query(sql: str, cwd: Path, *extra: str) -> subprocess.CompletedProcess:
    """Invoke the CLI the way an agent would -- as a process, not an import.

    A test that called `_rows` directly would pass while `main()` routed around
    it, which is exactly the shape of the original bug.
    """
    return subprocess.run(
        [sys.executable, "-m", "run.query", sql, *extra],
        capture_output=True, text=True, cwd=cwd, timeout=300,
        env={**os.environ, "PYTHONPATH": str(ROOT)})


@pytest.mark.parametrize("sql,artifact", [
    ("VACUUM INTO 'probe.db'", "probe.db"),
    ("ATTACH DATABASE 'probe2.db' AS w", "probe2.db"),
])
def test_file_writing_statements_leave_no_file(sql, artifact, tmp_path):
    r = run_query(sql, tmp_path)

    assert "refused" in (r.stdout + r.stderr).lower(), r.stdout + r.stderr
    assert not (tmp_path / artifact).exists(), \
        f"{sql} wrote a file through a read-only connection"


@pytest.mark.parametrize("sql", [
    "DELETE FROM graded_legs",
    "DROP TABLE graded_legs",
    "UPDATE graded_legs SET over_hit = 1",
    "SELECT 1; DROP TABLE graded_legs",
])
def test_writes_are_refused(sql, tmp_path):
    r = run_query(sql, tmp_path)

    assert "refused" in (r.stdout + r.stderr).lower(), r.stdout + r.stderr


def test_a_read_still_works(tmp_path):
    r = run_query("SELECT 1 AS one", tmp_path)

    assert r.returncode == 0, r.stderr
    assert "one" in r.stdout


def test_the_examples_all_pass_their_own_fence():
    """Every canned analysis must still be runnable.

    A gate tight enough to block the tool's own examples is a gate that gets
    turned off rather than fixed.
    """
    from run.query import EXAMPLES, _assert_read

    for name, (_why, sql) in EXAMPLES.items():
        _assert_read(sql)  # raises SystemExit if it would be refused


# THE DUCKDB PATH IS THE MORE DANGEROUS ONE and gets its own test: it is not a
# read-only handle at all, and a plain SELECT there read config.local.json --
# the ParlayAPI key and the ntfy command secret -- until the sandbox went in.
no_duckdb = pytest.mark.skipif(
    importlib.util.find_spec("duckdb") is None, reason="duckdb not installed")


@no_duckdb
def test_the_event_log_cannot_read_the_secrets_file(tmp_path):
    secrets = ROOT / "config.local.json"
    if not secrets.exists():
        pytest.skip("no config.local.json on this box")

    r = run_query(
        f"SELECT * FROM read_json_auto('{secrets.as_posix()}')",
        tmp_path, "--events")

    out = r.stdout + r.stderr
    assert r.returncode != 0 or "Permission Error" in out, \
        "the event-log path read the secrets file"
    # And whatever happened, no key may appear in the output.
    key = json.loads(secrets.read_text(encoding="utf-8")).get(
        "parlay_api_key", "")
    if key:
        assert key not in out, "a live API key reached stdout"


@no_duckdb
def test_the_event_log_cannot_write_a_file(tmp_path):
    r = run_query("COPY (SELECT 1) TO 'evil.csv'", tmp_path, "--events")

    assert "refused" in (r.stdout + r.stderr).lower()
    assert not (tmp_path / "evil.csv").exists()
