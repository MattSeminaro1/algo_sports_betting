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


# ------------------------- every way the fetch dies, not just the login

class _Boom:
    """A scraper that dies before any session question is reached."""

    def __init__(self, *a, **kw):
        raise RuntimeError("Chrome would not launch")


class _WarmUpFails:
    """The DataDome path -- more common than an expired cookie, and it needed
    retries added in c752d3e."""

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def warm_up(self):
        raise pp_account.ScrapeError("DataDome challenge not solved")

    def get_json(self, url):
        raise AssertionError("never reached")


class _ServerError:
    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def warm_up(self):
        pass

    def get_json(self, url):
        raise pp_account.ScrapeError("HTTP 503 Service Unavailable")


@pytest.mark.parametrize("scraper,exc", [
    (_Boom, RuntimeError),
    (_WarmUpFails, pp_account.ScrapeError),
    (_ServerError, pp_account.ScrapeError),
])
def test_mining_survives_any_fetch_failure(monkeypatch, scraper, exc):
    """Catching only NotSignedIn fixed ONE of the ways the fetch dies.

    The constructor raising, warm_up failing the bot check, and a non-401
    ScrapeError all still skipped the offline work -- and the principle is
    about the work, not about one exception type.
    """
    called = {}
    from shared import accountstore

    monkeypatch.setattr(pp_account, "PrizePicksScraper", scraper)
    monkeypatch.setattr(accountstore, "mine_wagers_from_ledger",
                        lambda: called.setdefault("mined", True) and {} or {})
    with pytest.raises(exc):
        pp_account.daily()
    assert called.get("mined"), f"{scraper.__name__} skipped the mining"


def test_the_original_exception_is_what_surfaces(monkeypatch):
    """Which failure mode happened is the whole diagnostic value."""
    monkeypatch.setattr(pp_account, "PrizePicksScraper", _ServerError)
    with pytest.raises(pp_account.ScrapeError, match="503"):
        pp_account.daily()


def test_a_non_login_failure_is_not_recorded_as_signed_out(monkeypatch):
    """Otherwise the digest tells you to re-login when Chrome was the
    problem, and you go and do the wrong thing."""
    import json

    from shared import db

    monkeypatch.setattr(pp_account, "PrizePicksScraper", _ServerError)
    with pytest.raises(pp_account.ScrapeError):
        pp_account.daily()
    row = db.connect().execute(
        "SELECT metrics FROM runs WHERE job='account_batch' "
        "ORDER BY started_ts DESC LIMIT 1").fetchone()
    m = json.loads(row["metrics"])
    assert m["signed_in"] == 1
    assert "503" in m["fetch_failed"]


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


class _Working:
    """A scraper whose session is fine, so only the mining can fail.

    /users/current returns one resource object; every list endpoint returns an
    empty collection. Getting that wrong makes record_entries iterate the keys
    of a dict and fail on a str, which is a stub bug wearing a product bug's
    clothes.
    """

    def __init__(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def warm_up(self):
        pass

    def get_json(self, url):
        if "users/current" in url:
            return {"data": {"attributes": {"credit": 10.0}}}
        return {"data": [], "included": [], "meta": {}}


# --------------------- a failing mine must not erase the fetch failure

def test_a_mining_failure_does_not_hide_the_fetch_failure(monkeypatch):
    """`failure` was held in a local and re-raised at the very end, so
    anything raising in between jumped clean over both the run.update and the
    re-raise. The runs row then recorded the mining error with no signed_in
    and no fetch_failed -- losing the login diagnosis and the fetch diagnosis
    at once, which is the exact path the wider except was added to protect."""
    import json

    from shared import accountstore, db

    monkeypatch.setattr(pp_account, "PrizePicksScraper", _ServerError)
    monkeypatch.setattr(
        accountstore, "mine_wagers_from_ledger",
        lambda: (_ for _ in ()).throw(RuntimeError("database is locked")))

    # The FETCH failure stays primary: it happened first and is usually cause.
    with pytest.raises(pp_account.ScrapeError, match="503"):
        pp_account.daily()

    row = db.connect().execute(
        "SELECT metrics FROM runs WHERE job='account_batch' "
        "ORDER BY started_ts DESC LIMIT 1").fetchone()
    m = json.loads(row["metrics"])
    assert "503" in m["fetch_failed"]
    assert "database is locked" in m["mine_failed"]


def test_a_mining_failure_alone_still_raises_and_is_recorded(monkeypatch):
    """With no fetch failure to outrank it, the mining error is the fault.

    The `raises` half of this passed before the fix too -- the old code let a
    mining exception propagate straight out, so it is documentation, not a
    guard. The METRIC is the guard: run.update sat after the mining and was
    skipped entirely when it raised, so the run recorded nothing at all about
    why it failed.
    """
    import json

    from shared import accountstore, db

    monkeypatch.setattr(pp_account, "PrizePicksScraper", _Working)
    monkeypatch.setattr(
        accountstore, "mine_wagers_from_ledger",
        lambda: (_ for _ in ()).throw(RuntimeError("disk full")))
    with pytest.raises(RuntimeError, match="disk full"):
        pp_account.daily()

    row = db.connect().execute(
        "SELECT metrics FROM runs WHERE job='account_batch' "
        "ORDER BY started_ts DESC LIMIT 1").fetchone()
    m = json.loads(row["metrics"])
    assert "disk full" in m["mine_failed"]
    assert m["signed_in"] == 1        # the fetch was fine; do not send the
                                      # reader off to re-login


def test_the_run_is_still_updated_when_mining_fails(monkeypatch):
    """run.update sits in a `finally` now -- a raise used to skip it."""
    import json

    from shared import accountstore, db

    monkeypatch.setattr(pp_account, "PrizePicksScraper", _ServerError)
    monkeypatch.setattr(
        accountstore, "mine_wagers_from_ledger",
        lambda: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(pp_account.ScrapeError):
        pp_account.daily()
    row = db.connect().execute(
        "SELECT metrics FROM runs WHERE job='account_batch' "
        "ORDER BY started_ts DESC LIMIT 1").fetchone()
    assert json.loads(row["metrics"])["signed_in"] == 1


# ------------------------------------------- the wrappers report their status

# run.stream is deliberately NOT here: a wrapper's python is a grandchild of
# the task, so Stop-ScheduledTask left the collector running unsupervised. It
# logs itself with --log instead. See install_tasks.ps1.
WRAPPERS = ["run_account.cmd", "run_coverage_audit.cmd", "run_daily.cmd",
            "run_weather.cmd", "run_watchdog.cmd"]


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
