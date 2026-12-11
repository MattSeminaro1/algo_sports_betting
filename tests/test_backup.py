"""Backups, and the verification that makes them worth having.

An unverified backup is a hope. Every test here is about the copy being
provably readable and complete, or the failure being loud.

The ordering in TREES is also load-bearing and tested: data/raw is more
irreplaceable than board.db, which reverses most people's instinct. The
database is derived -- run.backfill rebuilds it from raw plus free APIs -- but
each raw file is one scrape of a board that no longer exists anywhere.
"""

import sqlite3
import time

import pytest

from run import backup
from shared import db, outcomestore


def _seed():
    outcomestore.record("g1", "p1", "hits", 2.0, "mlb_statsapi")
    outcomestore.record("g1", "p2", "hits", 0.0, "mlb_statsapi")


@pytest.fixture()
def small_repo(tmp_path, monkeypatch):
    """A miniature source tree for backup.run to copy FROM.

    `run(to, ...)` names the destination; the source is always backup.ROOT, so
    every end-to-end test here mirrored the LIVE archive into tmp_path. That
    was cheap while data/events held a few megabytes a day.

    It is not cheap now. Once the collector went from 4 hardcoded sports to 34
    resolved ones, that tree became 1.6 GB, and six tests copying it wrote
    ~10 GB per suite run -- 20 GB of pytest temp directories, and the machine
    losing 14 GB of free space in a night, which is how this was found.

    The tests still exercise the real mirror, verify and prune logic. They just
    do it against a tree whose size is the test's business rather than however
    much the collector captured overnight.
    """
    src = tmp_path / "repo"
    for rel in ("data/raw", "data/events", "data/reports"):
        d = src / rel
        d.mkdir(parents=True)
        (d / "sample.json").write_text('{"ok": true}', encoding="utf-8")
    monkeypatch.setattr(backup, "ROOT", src)
    return src


class TestPriorityOrdering:
    def test_raw_payloads_come_before_everything(self):
        """An interrupted run should leave the things that cannot be rebuilt,
        not the ones that can."""
        assert backup.TREES[0][0] == "data/raw"

    def test_the_reason_is_written_down(self):
        why = backup.TREES[0][1]
        assert "CANNOT" in why or "cannot" in why


class TestDatabaseCopy:
    def test_it_produces_a_readable_database(self, tmp_path):
        _seed()
        dest = tmp_path / "board.db"
        backup.backup_db(dest)
        con = sqlite3.connect(dest)
        assert con.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0] == 2

    def test_it_uses_the_online_api_not_a_file_copy(self):
        """`copy board.db` while anything holds it open can miss the WAL or
        tear mid-page. The bridge and UI hold long-lived connections, so this
        is not hypothetical."""
        import inspect
        src = inspect.getsource(backup.backup_db)
        assert ".backup(" in src
        assert "shutil.copy" not in src

    def test_it_works_while_the_database_is_in_use(self, tmp_path):
        _seed()
        live = db.connect()
        live.execute("SELECT COUNT(*) FROM outcomes")   # hold a reader open
        dest = tmp_path / "board.db"
        backup.backup_db(dest)
        assert dest.stat().st_size > 0


class TestVerify:
    def test_a_good_copy_verifies(self, tmp_path):
        _seed()
        backup.backup_db(tmp_path / "board.db")
        v = backup.verify_db(tmp_path / "board.db")
        assert v["ok"] and v["integrity"] == "ok"
        assert v["counts"]["outcomes"] == 2

    def test_a_missing_file_fails(self, tmp_path):
        v = backup.verify_db(tmp_path / "nope.db")
        assert v["ok"] is False and v["error"] == "missing"

    def test_a_corrupt_file_fails_rather_than_raising(self, tmp_path):
        p = tmp_path / "board.db"
        p.write_bytes(b"this is not a database")
        v = backup.verify_db(p)
        assert v["ok"] is False

    def test_a_truncated_copy_fails(self, tmp_path):
        """The failure mode a size check would miss and integrity_check
        catches."""
        _seed()
        p = tmp_path / "board.db"
        backup.backup_db(p)
        data = p.read_bytes()
        p.write_bytes(data[:len(data) // 2])
        assert backup.verify_db(p)["ok"] is False

    def test_source_growth_after_the_snapshot_is_not_a_mismatch(self, tmp_path):
        """A job may run between snapshot and verification. Fewer rows in the
        copy is normal; MORE would mean the copy is of a different database."""
        _seed()
        p = tmp_path / "board.db"
        backup.backup_db(p)
        outcomestore.record("g1", "p3", "hits", 1.0, "mlb_statsapi")
        v = backup.verify_db(p)
        assert v["ok"] is True and v["mismatched"] == []


class TestIncremental:
    def test_the_first_run_copies_everything(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.json").write_text("x" * 100, encoding="utf-8")
        r = backup._mirror(src, tmp_path / "dst")
        assert r["copied"] == 1 and r["skipped"] == 0

    def test_the_second_run_copies_nothing(self, tmp_path):
        """Both trees are append-only, so same-name-same-size is sound and
        turns a 233MB copy into a handful of files."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.json").write_text("x" * 100, encoding="utf-8")
        backup._mirror(src, tmp_path / "dst")
        r = backup._mirror(src, tmp_path / "dst")
        assert r["copied"] == 0 and r["skipped"] == 1

    def test_a_changed_size_is_recopied(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        f = src / "a.json"
        f.write_text("x" * 100, encoding="utf-8")
        backup._mirror(src, tmp_path / "dst")
        f.write_text("x" * 200, encoding="utf-8")
        assert backup._mirror(src, tmp_path / "dst")["copied"] == 1

    def test_nested_directories_are_preserved(self, tmp_path):
        src = tmp_path / "src" / "date=2026-09-04" / "venue=kalshi"
        src.mkdir(parents=True)
        (src / "events.jsonl").write_text("{}", encoding="utf-8")
        backup._mirror(tmp_path / "src", tmp_path / "dst")
        assert (tmp_path / "dst" / "date=2026-09-04" / "venue=kalshi"
                / "events.jsonl").exists()


class TestPrune:
    def _snaps(self, root, names):
        for n in names:
            (root / n).mkdir(parents=True)

    def test_it_keeps_the_newest(self, tmp_path):
        self._snaps(tmp_path, ["2026-09-01", "2026-09-02", "2026-09-03"])
        dropped = backup.prune(tmp_path, keep=2)
        assert dropped == ["2026-09-01"]
        assert (tmp_path / "2026-09-03").exists()

    def test_nothing_is_dropped_under_the_limit(self, tmp_path):
        self._snaps(tmp_path, ["2026-09-01"])
        assert backup.prune(tmp_path, keep=7) == []

    def test_keep_zero_is_treated_as_no_pruning(self, tmp_path):
        """A misread flag must not be the thing that deletes every backup."""
        self._snaps(tmp_path, ["2026-09-01", "2026-09-02"])
        assert backup.prune(tmp_path, keep=0) == []
        assert (tmp_path / "2026-09-01").exists()

    def test_unrelated_directories_are_untouched(self, tmp_path):
        self._snaps(tmp_path, ["2026-09-01", "notes"])
        backup.prune(tmp_path, keep=0)
        backup.prune(tmp_path, keep=1)
        assert (tmp_path / "notes").exists()


class TestEndToEnd:
    def test_a_full_run_verifies(self, tmp_path, small_repo):
        _seed()
        r = backup.run(tmp_path, keep=7, verbose=False)
        assert r["verify"]["ok"] is True
        assert r["db"]["bytes"] > 0

    def test_every_declared_tree_is_actually_copied(self, tmp_path, small_repo):
        """The trees are the point of the backup, so a fixture that made them
        small must not also make them absent."""
        backup.run(tmp_path, keep=7, verbose=False)
        dest = next(tmp_path.glob("????-??-??"))
        for rel, _ in backup.TREES:
            assert (dest / rel / "sample.json").exists(), rel

    def test_it_is_recorded_in_the_run_log(self, tmp_path, small_repo):
        from shared import runlog
        backup.run(tmp_path, keep=7, verbose=False)
        last = runlog.last("backup")
        assert last and last["status"] == "ok"

    def test_latest_reports_the_newest_snapshot(self, tmp_path, small_repo):
        backup.run(tmp_path, keep=7, verbose=False)
        got = backup.latest(tmp_path)
        assert got and got["has_db"] and got["age_h"] < 1


class TestDoctorIntegration:
    def test_an_unconfigured_backup_warns(self, monkeypatch):
        """The pipeline runs fine without one, right up until the disk does
        not."""
        from run import doctor
        monkeypatch.setattr(backup, "configured_path", lambda: None)
        r = doctor.check_backup()
        assert r.status == doctor.WARN
        assert "backup_path" in r.fix

    def test_a_configured_but_never_run_backup_warns(self, monkeypatch, tmp_path):
        from run import doctor
        monkeypatch.setattr(backup, "configured_path", lambda: tmp_path)
        assert doctor.check_backup().status == doctor.WARN

    def test_a_fresh_backup_passes(self, monkeypatch, tmp_path, small_repo):
        from run import doctor
        _seed()
        backup.run(tmp_path, keep=7, verbose=False)
        monkeypatch.setattr(backup, "configured_path", lambda: tmp_path)
        assert doctor.check_backup().status == doctor.OK

    def test_a_stale_backup_warns(self, monkeypatch, tmp_path, small_repo):
        from run import doctor
        _seed()
        backup.run(tmp_path, keep=7, verbose=False)
        monkeypatch.setattr(backup, "configured_path", lambda: tmp_path)
        monkeypatch.setattr(backup, "latest", lambda to=None: {
            "date": "2026-01-01", "age_h": 999.0, "db_mb": 1, "has_db": True})
        assert doctor.check_backup().status == doctor.WARN


# ---------------------------------------------------------------- retention

# THE DESTINATION WAS SET TO "" AND THE JOB FAILED DAILY FOR IT.
#
# `backup_path` was present in config.local.json as an empty string -- added
# as a placeholder and never filled -- so `algo - backup` exited rc=1 every
# night while the key looked configured to anyone reading the file. An empty
# string must be treated as absent, not as a path.
def test_an_empty_backup_path_reads_as_unconfigured(monkeypatch):
    from run import backup

    monkeypatch.setattr(backup, "_load_local", lambda: {"backup_path": ""},
                        raising=False)
    import shared.config
    monkeypatch.setattr(shared.config, "_load_local", lambda: {"backup_path": ""})

    assert backup.configured_path() is None


def test_a_real_backup_path_is_returned(monkeypatch, tmp_path):
    import shared.config
    from run import backup

    monkeypatch.setattr(shared.config, "_load_local",
                        lambda: {"backup_path": str(tmp_path)})

    assert backup.configured_path() == tmp_path


# RETENTION IS CONFIGURED, NOT BAKED INTO THE TASK. The scheduled task runs
# `-m run.backup` with no arguments, so a --keep in the argument list would
# need an ELEVATED re-install to change. It is tuned against the size of the
# destination -- 7 snapshots is ~3.2 GB, fine on a spare disk and not fine in
# a synced cloud folder -- so it belongs beside the path it depends on.
def test_keep_falls_back_when_unset(monkeypatch):
    import shared.config
    from run import backup

    monkeypatch.setattr(shared.config, "_load_local", lambda: {})
    assert backup.configured_keep() == 7
    assert backup.configured_keep(default=3) == 3


def test_keep_is_read_from_config(monkeypatch):
    import shared.config
    from run import backup

    monkeypatch.setattr(shared.config, "_load_local", lambda: {"backup_keep": 3})
    assert backup.configured_keep() == 3


def test_a_zero_or_empty_keep_does_not_delete_everything(monkeypatch):
    """0 would prune every snapshot. Treated as unset, like the path is."""
    import shared.config
    from run import backup

    monkeypatch.setattr(shared.config, "_load_local", lambda: {"backup_keep": 0})
    assert backup.configured_keep() == 7

    monkeypatch.setattr(shared.config, "_load_local", lambda: {"backup_keep": ""})
    assert backup.configured_keep() == 7
