"""Put the repo root on sys.path so tests import the packages directly.

Without this, `pytest` from the repo root cannot see `batch_pickem` or
`shared` -- there is no installed package and no src layout, and requiring
PYTHONPATH to be set by hand would mean the agent daemon's pre-commit gate
fails for a reason that has nothing to do with the change under test.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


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
