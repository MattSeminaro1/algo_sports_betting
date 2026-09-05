"""Put the repo root on sys.path so tests import the packages directly.

Without this, `pytest` from the repo root cannot see `batch_pickem` or
`shared` -- there is no installed package and no src layout, and requiring
PYTHONPATH to be set by hand would mean the agent daemon's pre-commit gate
fails for a reason that has nothing to do with the change under test.
"""

import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# REDIRECT BEFORE COLLECTION, not just before each test.
#
# The autouse fixture below runs per TEST, which is far too late: pytest first
# IMPORTS every test module, and several of them import shared.views,
# shared.accountstore or shared.metrics at module scope. Those connect and run
# DDL as an import side effect -- db.register() and db.ensure_column() both
# call db.connect() -- so collection was opening data/board.db, the real
# betting database, and issuing schema writes against it.
#
# That is not a theory. Collection failed with 15 errors and
# "sqlite3.OperationalError: database is locked" because it lost a write race
# to the running services. A lock is the LUCKY outcome: the same code path
# with nothing else holding the file succeeds, and quietly alters production
# schema instead.
#
# conftest.py is imported before any test module, so repointing here closes
# the window entirely. The per-test fixture still gives each test its own
# fresh file; this only guarantees that the fallback is never production.
# ---------------------------------------------------------------------------
_COLLECT_DIR = Path(tempfile.mkdtemp(prefix="algo-collect-"))

import shared.db as _db  # noqa: E402 -- must follow the sys.path insert above

_PRODUCTION_DB = _db.DB_PATH
_db.DB_PATH = _COLLECT_DIR / "collect.db"


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_COLLECT_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def production_db_untouched():
    """Fail loudly if anything re-points the suite back at the real database.

    Cheap, and it turns a silent corruption into a red test. The suite has
    written to production twice already -- once through a fixture that landed
    210 entries in the balance series, once through a repro script placed
    outside tests/ where the isolation fixture does not apply.
    """
    yield
    assert _db.DB_PATH != _PRODUCTION_DB, (
        f"a test pointed shared.db at the production database "
        f"({_PRODUCTION_DB}); anything it wrote is in the real betting record")


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    """Point every test at its own throwaway database.

    Without this the suite writes into data/board.db -- the real one. It did:
    a fixture with credit=41.5 and 210 entries landed in the balance series
    next to genuine snapshots, corrupting the exact data the Performance page
    charts. A test that can reach production data will eventually write to it,
    so the isolation is autouse rather than opt-in.

    Both the connection and the applied-schema set are process-global caches in
    shared.db, so both have to be cleared for the redirect to take effect.
    """
    import shared.db as db

    def reset():
        con = getattr(db._local, "con", None)
        if con is not None:
            try:
                con.close()
            except Exception:      # noqa: BLE001 -- teardown must not fail
                pass
            del db._local.con
        db._applied.clear()

    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    reset()
    yield
    reset()
