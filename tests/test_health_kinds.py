"""Batch, stream and the account ledger -- three things that fail differently.

Shown as one undifferentiated list, they were unreadable: "did it run today"
says yes forever for a stream after one start, and says no always for a
service. The account ledger was worse than unreadable -- it was reported green
for days while frozen, because the check watched a number the LIVE BRIDGE
keeps fresh without any signed-in session.
"""

import time

import pytest

from run import watchdog
from shared import accountstore, db, runlog


class TestJobKinds:
    def test_scheduled_jobs_are_batch(self):
        for j in ("sync_games", "settle_outcomes", "snapshot_lines",
                  "digest", "backup", "account_batch"):
            assert runlog.JOB_KIND[j] == "batch"

    def test_continuous_collectors_are_streams(self):
        assert runlog.JOB_KIND["stream"] == "stream"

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

    def test_it_quotes_the_real_failure_instead_of_prescribing_login(self):
        """2026-10-16: both stale, and the batch died on DataDome -- yet the
        push said balances were fresh and to run --login, which re-opens
        PrizePicks into the block."""
        self._account(snapshot_age_h=94, entries_age_h=58)
        con = db.connect()
        with db.write_lock:
            con.execute(
                "INSERT INTO runs(job, started_ts, status, error) "
                "VALUES('account_batch', ?, 'failed', ?)",
                (time.time() - 3600,
                 "RuntimeError: DataDome check failed 3 times: TimeoutError"))
            con.commit()
        body = watchdog.check_account()["body"]
        assert "DataDome" in body
        assert "stale too (94h)" in body
        assert "fresh" not in body
        assert "NOT SIGNED IN" not in body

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
