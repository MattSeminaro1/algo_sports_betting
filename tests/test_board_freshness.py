"""The board-staleness guard, and the scraper retry that should prevent it.

Both exist because of 2026-09-03. The scrape hit `HTTP 403 for
https://api.prizepicks.com/leagues` -- the first API call after a PASSING bot
check -- and `fetch_leagues()` had no retry, so one blocked request aborted the
whole scrape. daily.py printed "scrape failed; continuing with existing board"
and carried on against a 24h-old board.

What that produced was not an obviously broken report. It was a confident wrong
one: all 25 built entries were dropped as "already locked (earliest leg
started)" -- true of YESTERDAY's games, and indistinguishable from a genuine
no-edge day -- while Sections 1 and 2 printed 20+ plays built by matching
today's live book quotes onto yesterday's PrizePicks lines.

`_matched_fresh()` did not catch it because it guards the wrong file:
matched_latest.jsonl was rewritten on schedule that day. Freshness of the match
says nothing about freshness of the board it matched against.

4 of 28 logged runs (14%) failed the same way.
"""

import datetime
import json
import os
import time
import types

import pytest

from batch_pickem import daily
from batch_pickem.prizepicks import (BLOCKED_STATUSES, PrizePicksScraper,
                                     ScrapeError)


def _write_board(tmp_path, monkeypatch, age_hours: float, rows=None):
    """Put a board on disk with a chosen mtime and point daily.py at it."""
    p = tmp_path / "board_latest.jsonl"
    rows = rows if rows is not None else [
        {"player_display_name": "Test Player", "league": "MLB",
         "start_time": "2026-09-03T23:40:00+00:00"}]
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    when = time.time() - age_hours * 3600
    os.utime(p, (when, when))
    monkeypatch.setattr(daily, "BOARD", p)
    return p


def _freeze(monkeypatch, now: float):
    """Pin daily's clock so date-boundary cases don't depend on run time.

    Both halves of _board_fresh() are only exercisable at particular hours --
    a same-day board >12h old needs an afternoon run, a previous-day board
    <12h old needs a morning one -- so with the real clock one of the two
    always skips, and the half it covers is the half nobody tested.
    """
    monkeypatch.setattr(daily, "time", types.SimpleNamespace(
        time=lambda: now, strftime=time.strftime, sleep=time.sleep))


class TestBoardFresh:
    def test_a_board_written_now_is_fresh(self, tmp_path, monkeypatch):
        _write_board(tmp_path, monkeypatch, 0.0)
        assert daily._board_fresh()

    def test_yesterdays_board_is_stale(self, tmp_path, monkeypatch):
        """The exact 2026-09-03 shape: a board from the previous 5PM scrape."""
        _write_board(tmp_path, monkeypatch, 24.0)
        assert not daily._board_fresh()

    def test_a_missing_board_is_stale(self, tmp_path, monkeypatch):
        monkeypatch.setattr(daily, "BOARD", tmp_path / "nope.jsonl")
        assert not daily._board_fresh()
        assert daily._board_age_hours() is None
        assert daily._board_age_str() == "MISSING"

    def test_same_day_but_too_old_is_stale(self, tmp_path, monkeypatch):
        """Same calendar day is NOT sufficient on its own.

        A board scraped at 00:30 and read at 5PM is same-day and 16.5h old, and
        every afternoon game on it has already started. Guarding on the date
        alone would wave it through.
        """
        p = _write_board(tmp_path, monkeypatch, 0.0)
        mtime = datetime.datetime.now().replace(
            hour=0, minute=30, second=0, microsecond=0).timestamp()
        os.utime(p, (mtime, mtime))
        _freeze(monkeypatch, mtime + 16.5 * 3600)

        assert daily._board_age_hours() > daily.MAX_BOARD_AGE_H
        assert not daily._board_fresh()

    def test_yesterday_late_read_this_morning_is_stale(self, tmp_path,
                                                       monkeypatch):
        """And the age cap is not sufficient on its own either.

        A 23:30 scrape read at 07:00 is only 7.5h old -- inside the cap -- but
        belongs to a slate that has finished. The date check is what catches
        it. Neither half of _board_fresh is redundant.
        """
        p = _write_board(tmp_path, monkeypatch, 0.0)
        y = datetime.datetime.now() - datetime.timedelta(days=1)
        mtime = y.replace(hour=23, minute=30, second=0,
                          microsecond=0).timestamp()
        os.utime(p, (mtime, mtime))
        _freeze(monkeypatch, mtime + 7.5 * 3600)

        assert daily._board_age_hours() < daily.MAX_BOARD_AGE_H
        assert not daily._board_fresh(), (
            "a board from a previous DAY must be stale even when recent")


class TestStaleBoardSuppressesPlays:
    def test_section_1_is_skipped_and_says_why(self, tmp_path, monkeypatch):
        _write_board(tmp_path, monkeypatch, 24.0)
        out = daily.section_edges()
        assert "SKIPPED" in out
        assert "board" in out.lower()
        # Must not be confusable with the stale-MATCH message, which sends the
        # reader to re-run the match rather than the scrape.
        assert "re-scrape" in out.lower()

    def test_book_legs_refuse_a_fresh_match_on_a_stale_board(
            self, tmp_path, monkeypatch):
        """The trap that made the bad report: fresh quotes, stale lines."""
        _write_board(tmp_path, monkeypatch, 24.0)
        monkeypatch.setattr(daily, "_matched_fresh", lambda: True)
        monkeypatch.setattr(daily, "load_legs",
                            lambda: pytest.fail("must not read stale lines"))
        assert daily._fresh_book_legs() == []

    def test_locked_entries_report_the_board_not_the_legs(
            self, tmp_path, monkeypatch):
        """The misleading line this replaces.

        On a stale board every leg's start time is in the past, so the per-leg
        rule fires and reports "already locked (earliest leg started)". That
        reads as "no edge tonight". The drop reason has to name the scrape.
        """
        _write_board(tmp_path, monkeypatch, 24.0)
        monkeypatch.setattr(daily, "_PLAYS", [object(), object()])
        daily._apply_locks()
        reasons = daily._DROPS["reasons"]
        assert daily._DROPS["built"] == 2
        joined = " ".join(reasons)
        assert "stale" in joined
        assert "already locked" not in joined
        assert daily._PLAYS == [], "unplaceable entries must not survive"

    def test_the_diagnosis_leads_with_the_scrape(self, tmp_path, monkeypatch):
        _write_board(tmp_path, monkeypatch, 24.0)
        monkeypatch.setattr(daily, "_DROPS", {"built": 0, "reasons": {}})
        first = daily._no_plays_diagnosis()[0]
        assert "SCRAPE DID NOT REFRESH" in first

    def test_the_banner_fires_only_when_stale(self, tmp_path, monkeypatch):
        _write_board(tmp_path, monkeypatch, 0.0)
        assert daily._board_stale_banner() == ""
        _write_board(tmp_path, monkeypatch, 24.0)
        assert "BOARD IS STALE" in daily._board_stale_banner()


class _FakePage:
    """Stands in for the Playwright page: replays a queue of fetch results."""

    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    def evaluate(self, _script, _args):
        self.calls += 1
        return self.results.pop(0)


class _FakeScraper:
    """PrizePicksScraper with the browser removed, so _fetch_json is testable.

    The two methods under test are borrowed from the real class rather than
    reimplemented, so this cannot drift away from what actually runs.
    """

    _fetch_json = PrizePicksScraper._fetch_json
    fetch_leagues = PrizePicksScraper.fetch_leagues

    def __init__(self, results):
        self._page = _FakePage(results)
        self.warms = 0

    @property
    def page(self):
        return self._page

    def warm_up(self, *a, **k):
        self.warms += 1


def _ok(payload):
    return {"status": 200, "body": json.dumps(payload)}


class TestFetchRetry:
    def test_a_403_is_retried_behind_a_fresh_warm_up(self):
        """The 2026-09-03 failure, one layer down."""
        s = _FakeScraper([{"status": 403, "body": ""},
                          _ok({"data": [{"id": "2"}]})])
        assert s.fetch_leagues() == [{"id": "2"}]
        assert s._page.calls == 2
        assert s.warms == 1, "a retry without re-warming just gets blocked again"

    def test_every_blocked_status_is_retried(self):
        for status in BLOCKED_STATUSES:
            s = _FakeScraper([{"status": status, "body": ""}, _ok({"data": []})])
            s._fetch_json("http://x")
            assert s._page.calls == 2, f"HTTP {status} should retry"

    def test_it_gives_up_after_the_attempt_budget(self):
        s = _FakeScraper([{"status": 403, "body": ""}] * 3)
        with pytest.raises(ScrapeError) as e:
            s._fetch_json("http://x", attempts=3)
        assert "403" in str(e.value)
        assert s._page.calls == 3, "must not retry forever"

    def test_a_real_api_error_is_not_retried(self):
        """404/500 are answers, not blocks. Retrying them wastes the run."""
        s = _FakeScraper([{"status": 404, "body": ""}])
        with pytest.raises(ScrapeError):
            s._fetch_json("http://x")
        assert s._page.calls == 1
        assert s.warms == 0

    def test_a_stalled_fetch_still_raises_immediately(self):
        """-1 is the AbortController timeout; scrape_board skips that league."""
        s = _FakeScraper([{"status": -1, "body": "fetch error: AbortError"}])
        with pytest.raises(ScrapeError) as e:
            s._fetch_json("http://x")
        assert "aborted" in str(e.value)
        assert s._page.calls == 1

    def test_success_on_the_first_try_never_warms(self):
        s = _FakeScraper([_ok({"data": [1]})])
        assert s._fetch_json("http://x") == {"data": [1]}
        assert s.warms == 0
        assert s._page.calls == 1

    def test_a_failing_re_warm_does_not_abort_the_retry(self):
        """warm_up raises when DataDome is having a bad minute; the fetch after
        it may still succeed, and on 2026-08-29 that is exactly what happened."""
        s = _FakeScraper([{"status": 403, "body": ""}, _ok({"data": []})])

        def _boom(*a, **k):
            raise RuntimeError("DataDome check failed 3 times")

        s.warm_up = _boom
        assert s._fetch_json("http://x") == {"data": []}
        assert s._page.calls == 2
