"""Batch, stream and the account ledger -- three things that fail differently.

Shown as one undifferentiated list, they were unreadable: "did it run today"
says yes forever for a stream after one start, and says no always for a
service. The account ledger was worse than unreadable -- it was reported green
for days while frozen, because the check watched a number the LIVE BRIDGE
keeps fresh without any signed-in session.
"""

import time

import pytest

from prediction import pickem_ui as ui
from run import watchdog
from shared import accountstore, db, runlog


@pytest.fixture(autouse=True)
def _clear():
    ui._health_cache = (None, 0.0)
    yield
    ui._health_cache = (None, 0.0)


class TestJobKinds:
    def test_scheduled_jobs_are_batch(self):
        for j in ("sync_games", "settle_outcomes", "snapshot_lines",
                  "digest", "backup", "account_batch"):
            assert ui.JOB_KIND[j] == "batch"

    def test_continuous_collectors_are_streams(self):
        assert ui.JOB_KIND["stream"] == "stream"

    def test_an_unknown_job_defaults_to_batch(self):
        """A new scheduled job should not silently be judged by stream rules,
        where 'it started once' would read as healthy forever."""
        with runlog.track("brand_new_job"):
            pass
        job = next(j for j in ui._health()["jobs"]
                   if j["job"] == "brand_new_job")
        assert job["kind"] == "batch"

    def test_the_payload_carries_the_kind(self):
        with runlog.track("sync_games"):
            pass
        job = next(j for j in ui._health()["jobs"] if j["job"] == "sync_games")
        assert job["kind"] == "batch"


class TestStreams:
    def _quote(self, sport, age_s):
        from shared import quotestore
        quotestore.upsert([{
            "player": "A Player", "market": "batter_hits", "line": 1.5,
            "book": "bet365", "over_american": -110, "under_american": -110,
        }], sport=sport)
        con = db.connect()
        with db.write_lock:
            con.execute("UPDATE quotes SET ingest_ts=? WHERE sport=?",
                        (time.time() - age_s, sport))
            con.commit()

    def test_a_recent_feed_is_live(self):
        self._quote("baseball_mlb", 60)
        s = next(x for x in ui._health()["streams"]
                 if x["venue"] == "baseball_mlb")
        assert s["live"] is True

    def test_a_silent_feed_is_not_live(self):
        """The failure a run log cannot see: a websocket that reconnected an
        hour ago and has delivered nothing since looks identical to a healthy
        one from process state alone."""
        self._quote("baseball_mlb", ui.STREAM_QUIET_S + 600)
        s = next(x for x in ui._health()["streams"]
                 if x["venue"] == "baseball_mlb")
        assert s["live"] is False
        assert s["quiet_s"] > ui.STREAM_QUIET_S

    def test_streams_are_not_in_the_batch_list(self):
        self._quote("baseball_mlb", 60)
        h = ui._health()
        assert all(j["kind"] == "batch" for j in h["jobs"])
        assert h["streams"]


class TestAccountLedger:
    """The check that reported green for two days while the ledger was dead."""

    def _account(self, snapshot_age_h, entries_age_h):
        con = db.connect()
        now = time.time()
        with db.write_lock:
            con.execute(
                "INSERT INTO account_snapshots(ts, credit_cents) VALUES(?,?)",
                (now - snapshot_age_h * 3600, 1000))
            con.execute(
                "INSERT INTO entries(entry_id, result, ingest_ts) VALUES(?,?,?)",
                ("e1", "won", now - entries_age_h * 3600))
            con.commit()

    def test_a_fresh_balance_does_not_excuse_a_stale_ledger(self):
        """The exact production shape: the live bridge kept balances current
        while the daily batch exited 2 with NOT SIGNED IN every morning."""
        self._account(snapshot_age_h=1, entries_age_h=48)
        r = watchdog.check_account()
        assert r and r["issue"] == "account_ledger_stale"
        assert "--login" in r["body"]

    def test_it_names_why_the_balance_looks_fine(self):
        self._account(snapshot_age_h=1, entries_age_h=48)
        assert "bridge" in watchdog.check_account()["body"]

    def test_both_fresh_is_quiet(self):
        self._account(snapshot_age_h=1, entries_age_h=1)
        assert watchdog.check_account() is None

    def test_no_entries_at_all_is_reported(self):
        self._account(snapshot_age_h=1, entries_age_h=1)
        con = db.connect()
        with db.write_lock:
            con.execute("DELETE FROM entries")
            con.commit()
        r = watchdog.check_account()
        assert r and r["issue"] == "account_no_entries"

    def test_health_reports_both_ages_separately(self):
        """They have different sources, so one number cannot stand for both."""
        self._account(snapshot_age_h=1, entries_age_h=48)
        a = ui._health()["account"]
        assert a["snapshot_age_h"] < 2 and a["entries_age_h"] > 40


class TestExploreLink:
    def test_the_health_payload_offers_a_datasette_url(self):
        assert "/board/graded_legs" in ui._health()["explore_url"]

    def test_it_falls_back_to_localhost_on_the_box(self, monkeypatch):
        monkeypatch.setattr(ui, "AUTH", None)
        assert ui.explore_url().startswith("http://127.0.0.1:8790/explore/")

    def test_it_reuses_the_tailnet_hostname(self, monkeypatch):
        """Localhost is useless from a phone, and the UI already knows the
        name it was reached on."""
        class _A:
            base_url = "https://box.tail1234.ts.net"
        monkeypatch.setattr(ui, "AUTH", _A())
        assert ui.explore_url() == \
            "https://box.tail1234.ts.net/explore/board/graded_legs"

    def test_it_is_a_path_not_a_port(self, monkeypatch):
        """The regression. The first version pointed at <host>:8790, which
        could never work: Datasette binds to localhost and tailscale serve was
        proxying only / to the UI. Nothing listened on 8790 off-box."""
        class _A:
            base_url = "https://box.tail1234.ts.net"
        monkeypatch.setattr(ui, "AUTH", _A())
        url = ui.explore_url()
        assert ":8790" not in url
        assert "/explore/" in url

    def test_a_trailing_slash_on_the_base_does_not_double_up(self, monkeypatch):
        class _A:
            base_url = "https://box.tail1234.ts.net/"
        monkeypatch.setattr(ui, "AUTH", _A())
        assert "//explore" not in ui.explore_url().replace("https://", "")
