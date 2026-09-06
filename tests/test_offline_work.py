"""Work that needs no session must not be skipped when the session is stale.

The daily account job exited 2 with NOT SIGNED IN at 09:00 every morning. That
is a real fault and it was reported. What was NOT visible: the job also stopped
MINING, and mining needs no session at all -- it reads transactions.raw out of
the local database.

So an expired cookie silently stopped entry OUTCOMES being recorded. Eight
wagers from 2026-09-02 to 09-04 were missing from /performance for days,
including a settled $60 return on a $20 stake and a refund, purely because
`mine_wagers_from_ledger()` sat after the fetch inside the block that aborted.

And nothing upstream caught it either: the .cmd wrapper ended on `echo`, so the
batch file exited with the status of the echo rather than of Python, and Task
Scheduler recorded rc=0. doctor.check_scheduled_tasks reads that column.
"""

import pathlib
import re

import pytest

from prediction import pp_account


ROOT = pathlib.Path(__file__).resolve().parents[1]


# --------------------------------------------- mining survives a stale login

class _NoSession:
    """A scraper whose session has expired the way a real one does."""

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def warm_up(self):
        pass

    def get_json(self, url):
        raise pp_account.ScrapeError("HTTP 401 Unauthorized")


@pytest.fixture()
def stale_login(monkeypatch):
    monkeypatch.setattr(pp_account, "PrizePicksScraper", _NoSession)


def test_a_stale_login_still_raises(stale_login):
    """It is a real fault: the run must be marked failed and the digest must
    still say the login needs renewing."""
    with pytest.raises(pp_account.NotSignedIn):
        pp_account.daily()


def test_mining_runs_anyway(stale_login, monkeypatch):
    """The whole point. Everything already downloaded keeps being processed."""
    called = {}

    from shared import accountstore

    def spy():
        called["mined"] = True
        return {"wagers": 3, "written": 3}

    monkeypatch.setattr(accountstore, "mine_wagers_from_ledger", spy)
    with pytest.raises(pp_account.NotSignedIn):
        pp_account.daily()
    assert called.get("mined"), (
        "an expired cookie skipped the ledger mining, which needs no session")


def test_the_run_is_recorded_as_failed(stale_login):
    from shared import db

    with pytest.raises(pp_account.NotSignedIn):
        pp_account.daily()
    row = db.connect().execute(
        "SELECT status FROM runs WHERE job='account_batch' "
        "ORDER BY started_ts DESC LIMIT 1").fetchone()
    assert row is not None and row[0] != "ok"


def test_the_run_records_that_it_was_not_signed_in(stale_login):
    """So the digest can say WHY nothing was fetched, rather than leaving a
    reader to infer it from an absence."""
    from shared import db

    with pytest.raises(pp_account.NotSignedIn):
        pp_account.daily()
    row = db.connect().execute(
        "SELECT metrics FROM runs WHERE job='account_batch' "
        "ORDER BY started_ts DESC LIMIT 1").fetchone()
    import json

    assert json.loads(row["metrics"])["signed_in"] == 0


# ------------------------------------------- the wrappers report their status

WRAPPERS = ["run_account.cmd", "run_coverage_audit.cmd", "run_daily.cmd",
            "run_weather.cmd"]


@pytest.mark.parametrize("name", WRAPPERS)
def test_a_wrapper_exits_with_pythons_status(name):
    """A .cmd exits with the status of its LAST command.

    Ending on `echo RUN END ... (exit %ERRORLEVEL%)` therefore exits 0 no
    matter what Python did -- the log said "exit 2" while Task Scheduler's
    Last Result said 0, and the doctor reads Last Result.
    """
    lines = [l.strip() for l in
             (ROOT / name).read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.strip().upper().startswith("REM")]
    last = lines[-1]
    runs_python = "python.exe" in last
    exits_with_rc = re.match(r"^exit /b %RC%$", last, re.I) is not None
    assert runs_python or exits_with_rc, (
        f"{name} ends on {last!r}; its exit status is that command's, not "
        f"Python's")


@pytest.mark.parametrize("name", WRAPPERS)
def test_the_status_is_captured_before_it_is_clobbered(name):
    """%ERRORLEVEL% is whatever the PREVIOUS command set, and `echo` sets it.
    Reading it after the echo reads the echo."""
    src = (ROOT / name).read_text(encoding="utf-8")
    if "exit /b %RC%" not in src:
        pytest.skip(f"{name} ends on the python call itself")
    body = [l.strip() for l in src.splitlines() if l.strip()]
    py = max(i for i, l in enumerate(body) if "python.exe" in l)
    setrc = next(i for i, l in enumerate(body) if l.upper().startswith("SET RC="))
    echo = next((i for i, l in enumerate(body)
                 if l.upper().startswith("ECHO RUN END")), len(body))
    assert py < setrc < echo, (
        f"{name}: RC must be captured after python and before the echo")
