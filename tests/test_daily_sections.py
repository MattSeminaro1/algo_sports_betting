"""One failing report section must cost that section, not the whole report.

2026-10-20 17:00: a single "curl: (35) Recv failure: Connection was reset"
from statsapi.mlb.com, inside section 2's lineup fetch, raised out of
_build_report. The match had already been paid for, section 1's book-priced
plays needed no lineups at all, and the run still ended with no report file
and no phone push.
"""

import pytest
from curl_cffi.requests.exceptions import SSLError

from batch_pickem import daily, lineups


@pytest.fixture
def report_env(monkeypatch, tmp_path):
    pushed = []
    monkeypatch.setattr(daily, "REPORTS", tmp_path)
    monkeypatch.setattr(daily, "_notify_phone", lambda today, c: pushed.append(today))
    monkeypatch.setattr(daily, "_apply_locks", lambda tonight_only=False: None)
    monkeypatch.setattr(daily, "_apply_paper_suppression", lambda: None)
    monkeypatch.setattr(daily, "_top_plays_block", lambda n=5: ("TOP", ""))
    monkeypatch.setattr(daily, "_board_fresh", lambda: True)
    monkeypatch.setattr(daily, "section_edges", lambda: "EDGES OK")
    monkeypatch.setattr(daily, "section_provider_correlation", lambda d: "PROV OK")
    monkeypatch.setattr(daily, "section_promos", lambda d: "PROMOS OK")
    monkeypatch.setattr(daily, "section_line_shift_watchlist", lambda: "SHIFT OK")
    return tmp_path, pushed


def _reset(*a, **k):
    raise SSLError("Failed to perform, curl: (35) Recv failure: Connection was reset")


def test_a_failing_section_still_writes_and_pushes_the_report(report_env, monkeypatch):
    out, pushed = report_env
    monkeypatch.setattr(daily, "section_fair_line_correlation", _reset)

    daily._build_report()

    report = next(out.glob("daily_*.txt")).read_text(encoding="utf-8")
    assert pushed, "the phone push was lost with the section"
    assert "EDGES OK" in report and "PROMOS OK" in report and "SHIFT OK" in report
    assert "SECTION 2. fair-line correlation FAILED" in report
    assert "Connection was reset" in report, "the report hides why"


def test_a_clean_run_reports_no_failures(report_env, monkeypatch):
    out, _ = report_env
    monkeypatch.setattr(daily, "section_fair_line_correlation", lambda d: "FAIR OK")

    daily._build_report()

    report = next(out.glob("daily_*.txt")).read_text(encoding="utf-8")
    assert "FAILED" not in report
    assert daily._SECTION_ERRORS == []


def test_errors_do_not_carry_over_between_runs(report_env, monkeypatch):
    monkeypatch.setattr(daily, "section_fair_line_correlation", _reset)
    daily._build_report()
    monkeypatch.setattr(daily, "section_fair_line_correlation", lambda d: "FAIR OK")
    daily._build_report()
    assert daily._SECTION_ERRORS == []


# ------------------------------------------------ the lineup fetch itself

class _Resp:
    status_code = 200

    def json(self):
        return {"dates": []}


def test_fetch_lineups_retries_a_reset_connection(monkeypatch):
    calls = []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) < 3:
            _reset()
        return _Resp()

    monkeypatch.setattr(lineups.requests, "get", flaky)
    monkeypatch.setattr(lineups, "BACKOFF_S", 0)

    lu = lineups.fetch_lineups("2026-10-20")

    assert len(calls) == 3 and lu.hitters == {}


def test_fetch_lineups_gives_up_after_its_attempts(monkeypatch):
    calls = []

    def dead(*a, **k):
        calls.append(1)
        _reset()

    monkeypatch.setattr(lineups.requests, "get", dead)
    monkeypatch.setattr(lineups, "BACKOFF_S", 0)

    with pytest.raises(SSLError):
        lineups.fetch_lineups("2026-10-20")
    assert len(calls) == lineups.ATTEMPTS
