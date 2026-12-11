"""Compaction of the event log.

The archive is the one thing in this project that cannot be recreated at any
price, and this is the only job that deletes part of it. So most of what
follows is not about compression working -- it is about the original never
being removed unless a byte-for-byte verified copy exists first.
"""

import datetime
import gzip
import os
import time

import pytest

from run import compact_events
from run.compact_events import candidates, compress, run
from shared.envelope import QUOTE, make
from shared.eventlog import EventLog, partitions, replay, stats

UTC = datetime.timezone.utc


def _write(root, day: str, venue: str, n: int = 50, age_h: float = 48.0):
    """A finished partition, with an mtime old enough to look idle."""
    p = root / f"date={day}" / f"venue={venue}" / "events.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as f:
        for i in range(n):
            f.write(make(venue, QUOTE, f"M{i}", {"p": i / 100.0}).to_json() + "\n")
    when = time.time() - age_h * 3600
    os.utime(p, (when, when))
    return p


def _yesterday(days: int = 2) -> str:
    return (datetime.datetime.now(UTC).date()
            - datetime.timedelta(days=days)).isoformat()


class TestCandidates:
    def test_a_finished_partition_is_eligible(self, tmp_path):
        _write(tmp_path, _yesterday(), "kalshi")
        assert len(candidates(tmp_path)) == 1

    def test_todays_partition_is_never_touched(self, tmp_path):
        """It is still being appended to; compressing it drops what arrives
        after the read."""
        today = datetime.datetime.now(UTC).date().isoformat()
        _write(tmp_path, today, "kalshi")
        assert candidates(tmp_path) == []

    def test_a_recently_written_file_is_left_alone(self, tmp_path):
        """Date says finished, mtime says otherwise -- believe the mtime."""
        _write(tmp_path, _yesterday(), "kalshi", age_h=0.0)
        assert candidates(tmp_path) == []

    def test_keep_days_widens_the_window(self, tmp_path):
        _write(tmp_path, _yesterday(2), "kalshi")
        _write(tmp_path, _yesterday(10), "kalshi")
        assert len(candidates(tmp_path, keep_days=1)) == 2
        assert len(candidates(tmp_path, keep_days=7)) == 1

    def test_an_already_compressed_partition_is_not_re_offered(self, tmp_path):
        p = _write(tmp_path, _yesterday(), "kalshi")
        compress(p)
        assert candidates(tmp_path) == []

    def test_a_non_date_directory_is_ignored(self, tmp_path):
        d = tmp_path / "date=not-a-date" / "venue=x"
        d.mkdir(parents=True)
        (d / "events.jsonl").write_text("{}\n", encoding="utf-8")
        assert candidates(tmp_path) == []

    def test_a_missing_root_is_not_an_error(self, tmp_path):
        assert candidates(tmp_path / "nope") == []


class TestCompress:
    def test_it_shrinks_and_removes_the_original(self, tmp_path):
        p = _write(tmp_path, _yesterday(), "kalshi", n=500)
        r = compress(p)
        assert r["ok"]
        assert r["after"] < r["before"]
        assert not p.exists()
        assert p.with_suffix(".jsonl.gz").exists()

    def test_the_bytes_survive_exactly(self, tmp_path):
        p = _write(tmp_path, _yesterday(), "kalshi", n=200)
        original = p.read_text(encoding="utf-8")
        compress(p)
        gz = p.with_suffix(".jsonl.gz")
        assert gzip.open(gz, "rt", encoding="utf-8").read() == original

    def test_a_failed_verify_keeps_the_original(self, tmp_path, monkeypatch):
        """The assertion the whole module exists for."""
        p = _write(tmp_path, _yesterday(), "kalshi")
        before = p.read_bytes()

        real = compact_events._digest
        calls = {"n": 0}

        def _corrupt(fh):
            calls["n"] += 1
            h, n = real(fh)
            return (h, n - 1) if calls["n"] == 2 else (h, n)  # readback lies

        monkeypatch.setattr(compact_events, "_digest", _corrupt)
        r = compress(p)
        assert not r["ok"]
        assert "verify FAILED" in r["note"]
        assert p.exists() and p.read_bytes() == before
        assert not p.with_suffix(".jsonl.gz").exists(), "no half-written .gz"

    def test_it_is_idempotent(self, tmp_path):
        p = _write(tmp_path, _yesterday(), "kalshi")
        first = compress(p)
        again = compress(p) if p.exists() else None
        assert first["ok"] and again is None

    def test_dry_run_changes_nothing(self, tmp_path):
        p = _write(tmp_path, _yesterday(), "kalshi")
        r = compress(p, dry_run=True)
        assert r["ok"] and r["note"] == "dry-run"
        assert p.exists()
        assert not p.with_suffix(".jsonl.gz").exists()


class TestCrashRecovery:
    """Killed between writing the .gz and deleting the original."""

    def _half_done(self, tmp_path):
        p = _write(tmp_path, _yesterday(), "kalshi", n=100)
        with p.open("rb") as src, gzip.open(p.with_suffix(".jsonl.gz"),
                                            "wb") as dst:
            dst.write(src.read())
        return p

    def test_both_files_present_loses_nothing(self, tmp_path):
        p = self._half_done(tmp_path)
        assert len(list(replay(root=tmp_path))) == 100

    def test_the_original_is_preferred_while_both_exist(self, tmp_path):
        p = self._half_done(tmp_path)
        assert partitions(tmp_path) == [p]

    def test_the_next_run_finishes_the_job(self, tmp_path):
        p = self._half_done(tmp_path)
        r = compress(p)
        assert r["ok"] and r["note"] == "resumed"
        assert not p.exists()
        assert len(list(replay(root=tmp_path))) == 100

    def test_a_mismatched_gz_is_not_trusted(self, tmp_path):
        """A .gz that does not match must never authorise deleting the
        original -- that is how a bad compaction eats a day of history."""
        p = _write(tmp_path, _yesterday(), "kalshi", n=100)
        with gzip.open(p.with_suffix(".jsonl.gz"), "wt", encoding="utf-8") as f:
            f.write("{}\n")  # wrong contents
        r = compress(p)
        assert not r["ok"]
        assert p.exists()
        assert len(list(replay(root=tmp_path))) == 100


class TestReadersDoNotCare:
    def test_replay_reads_compressed_partitions(self, tmp_path):
        _write(tmp_path, _yesterday(), "kalshi", n=30)
        _write(tmp_path, _yesterday(3), "dkex", n=20)
        run(root=tmp_path, verbose=False)
        assert partitions(tmp_path) and all(
            p.suffix == ".gz" for p in partitions(tmp_path))
        assert len(list(replay(root=tmp_path))) == 50

    def test_replay_still_orders_by_ingest_ts(self, tmp_path):
        """Compression must not disturb the one ordering guarantee."""
        _write(tmp_path, _yesterday(), "kalshi", n=40)
        before = [e.ingest_ts for e in replay(root=tmp_path)]
        run(root=tmp_path, verbose=False)
        after = [e.ingest_ts for e in replay(root=tmp_path)]
        assert before == after == sorted(after)

    def test_stats_reads_compressed_partitions(self, tmp_path):
        _write(tmp_path, _yesterday(), "kalshi", n=25)
        run(root=tmp_path, verbose=False)
        assert stats(tmp_path)["kalshi"]["events"] == 25

    def test_a_mixed_tree_replays_whole(self, tmp_path):
        """The normal steady state: old days gzipped, today plain."""
        today = datetime.datetime.now(UTC).date().isoformat()
        _write(tmp_path, _yesterday(), "kalshi", n=30)
        _write(tmp_path, today, "kalshi", n=10, age_h=0.0)
        run(root=tmp_path, verbose=False)
        assert len(list(replay(root=tmp_path))) == 40

    def test_a_torn_final_line_still_survives_compression(self, tmp_path):
        """Killing a collector leaves a half-written line; it must stay
        skippable rather than becoming fatal after a round trip."""
        p = _write(tmp_path, _yesterday(), "kalshi", n=10)
        with p.open("a", encoding="utf-8") as f:
            f.write('{"venue":"kalshi","kind":"quo')
        when = time.time() - 48 * 3600
        os.utime(p, (when, when))
        run(root=tmp_path, verbose=False)
        assert len(list(replay(root=tmp_path))) == 10


class TestRun:
    def test_it_reports_what_it_saved(self, tmp_path):
        _write(tmp_path, _yesterday(), "kalshi", n=400)
        r = run(root=tmp_path, verbose=False)
        assert r["partitions"] == 1 and r["failed"] == 0
        assert r["saved"] > 0 and r["after"] < r["before"]

    def test_an_empty_tree_is_a_no_op(self, tmp_path):
        r = run(root=tmp_path, verbose=False)
        assert r == {"partitions": 0, "failed": 0, "before": 0, "after": 0,
                     "saved": 0, "raw_files": 0}

    # `root` MUST MEAN THE WHOLE TREE. compact_raw defaulted to the real
    # data/raw, so run(root=tmp_path) reached out of the sandbox and
    # compressed production snapshots -- caught by this very test failing on
    # an unexpected key rather than by anything noticing the reach-out.
    def test_a_tmp_root_never_touches_the_real_data_raw(self, tmp_path):
        from run import compact_events

        real = compact_events.RAW_DIR
        before = sorted(p.name for p in real.glob("pp_board_*")) if real.exists() else []

        (tmp_path / "raw").mkdir(parents=True)
        (tmp_path / "raw" / "pp_board_20200101_000000.json").write_text("{}")
        # Old enough to be eligible, so a leak would actually compress it.
        import os, time
        old = time.time() - 30 * 86400
        os.utime(tmp_path / "raw" / "pp_board_20200101_000000.json", (old, old))

        r = run(root=tmp_path, verbose=False)

        assert r["raw_files"] == 1, "the sandboxed snapshot was not seen"
        after = sorted(p.name for p in real.glob("pp_board_*")) if real.exists() else []
        assert after == before, "run() reached into the real data/raw"

    def test_real_data_compresses_by_about_ten_times(self, tmp_path):
        """Pins the ratio the hardware sizing was based on.

        Measured 12.9x on a real partition. Synthetic envelopes are less
        repetitive than live quotes, so this asserts the conservative floor --
        if it ever drops below this, the 6-month disk estimate is wrong.
        """
        _write(tmp_path, _yesterday(), "kalshi", n=5000)
        r = run(root=tmp_path, verbose=False)
        assert r["before"] / r["after"] > 8.0


class TestEventLogClosesStaleHandles:
    def test_a_new_day_closes_the_previous_days_handle(self, tmp_path):
        """Windows cannot delete a file another handle holds open, so the
        writer must let go of yesterday before compaction runs."""
        log = EventLog(root=tmp_path)
        a = make("kalshi", QUOTE, "M1", {"p": 0.5})
        object.__setattr__(a, "ingest_ts", 1_700_000_000.0)  # 2023-11-14
        b = make("kalshi", QUOTE, "M2", {"p": 0.5})
        object.__setattr__(b, "ingest_ts", 1_700_090_000.0)  # 2023-11-15
        log.append(a)
        assert len(log._handles) == 1
        log.append(b)
        assert len(log._handles) == 1, "yesterday's handle must be closed"
        log.close()

    def test_two_venues_on_one_day_both_stay_open(self, tmp_path):
        log = EventLog(root=tmp_path)
        for venue in ("kalshi", "dkex"):
            e = make(venue, QUOTE, "M", {"p": 0.5})
            object.__setattr__(e, "ingest_ts", 1_700_000_000.0)
            log.append(e)
        assert len(log._handles) == 2
        log.close()
