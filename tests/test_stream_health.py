"""A stream's health is the age of what it WRITES, measured per venue.

Three things were being called "the stream" and they are not the same:

  BoardLive.Relay captures PrizePicks traffic into accountstore (Elixir,
                  phx/board_live -- was pickem_bridge until 2026-09-15)
  the event log   kalshi_weather / nws / parlayapi, hive-partitioned JSONL
  `quotes`        written by an ON-DEMAND odds fetch in the UI -- not a
                  stream at all

The dashboard measured the third and titled it "the stream's heartbeat". At
the moment it would have read "silent 17 hours", kalshi_weather and nws had
both written 36 seconds earlier. A false alarm on the panel whose whole job is
to be believed.
"""

import json
import pathlib
import time

import pytest

from shared import eventlog, metrics


@pytest.fixture()
def log(tmp_path):
    """An event log with venues of different ages.

    Writes NO parseable events, so freshness falls back to the file mtime.
    That is deliberate: these cases are about which venue is judged how, and
    the mtime path still has to work. `events` below is the fixture for the
    cases about where the timestamp comes from.
    """
    def venue(name, age_h, size=100):
        d = tmp_path / "date=2026-09-05" / f"venue={name}"
        d.mkdir(parents=True, exist_ok=True)
        p = d / "events.jsonl"
        p.write_bytes(b"x" * size)
        when = time.time() - age_h * 3600
        import os
        os.utime(p, (when, when))
        return p
    return venue


@pytest.fixture()
def events(tmp_path):
    """A venue whose last EVENT and file MTIME disagree -- the real case."""
    def venue(name, event_age_h, mtime_age_h, day="2026-09-02", gz=False):
        import gzip
        import json
        import os

        d = tmp_path / f"date={day}" / f"venue={name}"
        d.mkdir(parents=True, exist_ok=True)
        p = d / ("events.jsonl.gz" if gz else "events.jsonl")
        last = time.time() - event_age_h * 3600
        lines = "".join(
            json.dumps({"ingest_ts": last - n, "venue": name, "kind": "quote"})
            + "\n" for n in (2, 1, 0))
        if gz:
            p.write_bytes(gzip.compress(lines.encode()))
        else:
            p.write_text(lines, encoding="utf-8")
        when = time.time() - mtime_age_h * 3600
        os.utime(p, (when, when))
        return p
    return venue


# ---------------------------------------------------------- per venue

def test_each_venue_is_measured_separately(log, tmp_path):
    log("kalshi_weather", 0.01)
    log("nws", 0.02)
    log("parlayapi", 44.5)
    out = {v["venue"]: v for v in eventlog.venue_freshness(tmp_path)}
    assert set(out) == {"kalshi_weather", "nws", "parlayapi"}
    assert out["parlayapi"]["age_h"] > 40
    assert out["kalshi_weather"]["age_h"] < 1


def test_a_dead_venue_cannot_hide_behind_a_live_one(log, tmp_path):
    """The reason it is per venue and not pooled.

    A single 'stream age' reports the freshest feed, so one healthy venue
    makes every dead one invisible -- which is how a two-day outage sits
    unnoticed beside a feed writing every few seconds.
    """
    log("live", 0.01)
    log("dead", 48.0)
    rows = eventlog.venue_freshness(tmp_path)
    pooled = min(v["age_h"] for v in rows)      # what a pooled metric shows
    assert pooled < 1                            # ...looks perfectly healthy
    assert any(v["age_h"] > 24 for v in rows)    # ...while this is true


def test_newest_file_per_venue_wins(log, tmp_path):
    """A venue with an old compacted day and a live one today is LIVE."""
    d = tmp_path / "date=2026-09-01" / "venue=nws"
    d.mkdir(parents=True)
    old = d / "events.jsonl.gz"
    old.write_bytes(b"x" * 50)
    import os
    stale = time.time() - 96 * 3600
    os.utime(old, (stale, stale))
    log("nws", 0.01)

    out = {v["venue"]: v for v in eventlog.venue_freshness(tmp_path)}
    assert out["nws"]["age_h"] < 1
    assert out["nws"]["bytes"] == 150       # both files counted for size


def test_sorted_freshest_first(log, tmp_path):
    log("slow", 10.0)
    log("fast", 0.1)
    assert [v["venue"] for v in eventlog.venue_freshness(tmp_path)] == \
        ["fast", "slow"]


def test_no_event_log_is_empty_not_an_error(tmp_path):
    assert eventlog.venue_freshness(tmp_path / "nope") == []


# ------------------------------------------- the timestamp compaction moved

def test_the_last_event_wins_over_the_file_mtime(events, tmp_path):
    """COMPACTION REWRITES THE FILE, so mtime is not when the venue wrote.

    The live case: parlayapi's last event was 2026-09-02 22:37 and its file
    carried 2026-09-03 20:10, because the gzip pass touched it. Reading mtime
    reported the feed 21 hours fresher than it was -- and compaction runs on a
    schedule, so the longer a venue stays dead the more reliably something
    refreshes its apparent heartbeat.
    """
    events("parlayapi", event_age_h=66.0, mtime_age_h=44.0)
    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["age_h"] == pytest.approx(66.0, abs=0.1)
    assert v["from_mtime"] is False


def test_a_compacted_gz_partition_is_read_too(events, tmp_path):
    """parlayapi's only partition is already gzipped -- if .gz were skipped
    its age would come from mtime, which is the number compaction moved."""
    events("parlayapi", event_age_h=66.0, mtime_age_h=44.0, gz=True)
    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["age_h"] == pytest.approx(66.0, abs=0.1)
    assert v["from_mtime"] is False


def test_mtime_is_the_fallback_when_nothing_parses(log, tmp_path):
    """A partial final line, or a file of something else entirely."""
    log("junk", 3.0)
    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["from_mtime"] is True
    assert v["age_h"] == pytest.approx(3.0, abs=0.1)


# ------------------------------------- malformed input must not kill the sweep

def _write(tmp_path, venue, name, body, age_h=0.0, day="2026-09-02"):
    import os

    d = tmp_path / f"date={day}" / f"venue={venue}"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_bytes(body if isinstance(body, bytes) else body.encode())
    when = time.time() - age_h * 3600
    os.utime(p, (when, when))
    return p


@pytest.mark.parametrize("bad", ['{"ingest_ts": "2026-09-05T00:00:00Z"}',
                                 '{"ingest_ts": null}',
                                 '{"ingest_ts": {}}',
                                 '{"ingest_ts": "not a number"}'])
def test_a_non_numeric_timestamp_does_not_take_down_every_venue(tmp_path, bad):
    """The TypeError guard covered the parse but not the comparison.

    `ts > 1e11` on a str or None raises from OUTSIDE the try, and it
    propagates out of venue_freshness -- so one bad line in ONE venue's file
    loses the reading for ALL of them.
    """
    _write(tmp_path, "broken", "events.jsonl", bad + "\n")
    _write(tmp_path, "fine", "events.jsonl",
           json.dumps({"ingest_ts": time.time()}) + "\n")

    rows = eventlog.venue_freshness(tmp_path)
    assert {r["venue"] for r in rows} == {"broken", "fine"}
    assert next(r for r in rows if r["venue"] == "broken")["from_mtime"] is True


def test_one_bad_venue_does_not_cost_the_whole_metrics_sweep(tmp_path,
                                                             monkeypatch):
    """metrics.sample_all guarded the loop from OUTSIDE, so its own comment --
    "one bad venue must not cost the sweep" -- described the opposite of what
    it did. A dead sweep writes no series at all, while Grafana's unbounded
    "ORDER BY ts DESC LIMIT 1" keeps showing the last good value: green
    because measurement stopped."""
    _write(tmp_path, "nws", "events.jsonl",
           json.dumps({"ingest_ts": time.time()}) + "\n")
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)

    real = eventlog.venue_freshness

    def one_rotten(root=None):
        rows = real(root)
        return rows + [{"venue": "rotten"}]        # missing every key

    monkeypatch.setattr(eventlog, "venue_freshness", one_rotten)
    out = metrics.sample_all()
    assert out["stream_age_h.nws"] < 1
    assert out["streams_late"] == 0.0


def test_an_empty_sweep_writes_no_counter_rather_than_zero(tmp_path,
                                                           monkeypatch):
    """0 late must mean "nothing is late", never "nothing was measured"."""
    monkeypatch.setattr(eventlog, "venue_freshness",
                        lambda root=None: (_ for _ in ()).throw(OSError("x")))
    out = metrics.sample_all()
    assert "streams_late" not in out and "streams_live" not in out


def test_a_line_longer_than_the_tail_buffer_is_still_read(tmp_path):
    """A single oversized event yielded no complete line, so freshness fell
    back to the mtime this function exists to stop trusting -- silently."""
    now = time.time()
    fat = json.dumps({"ingest_ts": now, "payload": "x" * 200_000})
    _write(tmp_path, "nws", "events.jsonl", fat + "\n", age_h=48.0)

    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["from_mtime"] is False
    assert v["age_h"] < 1


def test_a_partial_final_line_falls_back_to_the_previous_event(tmp_path):
    """JSONL's crash story: the last line may be half-written."""
    now = time.time()
    body = (json.dumps({"ingest_ts": now - 60}) + "\n"
            + '{"ingest_ts": 178')       # killed mid-write
    _write(tmp_path, "nws", "events.jsonl", body)

    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["from_mtime"] is False
    assert v["age_h"] == pytest.approx(60 / 3600, abs=0.01)


# --------------------------------------- which file in the partition counts

def test_the_compaction_crash_state_reads_the_plain_file(tmp_path):
    """gzip written, original not yet removed -- compact_events tolerates
    this because Windows may still hold the original open.

    The gzip carries the newer MTIME and the plain file carries the newer
    EVENTS, so picking by mtime read a venue that wrote ten seconds ago as a
    day silent, and tripped `late`.
    """
    import gzip as gziplib

    now = time.time()
    _write(tmp_path, "nws", "events.jsonl",
           json.dumps({"ingest_ts": now - 10}) + "\n", age_h=24.0)
    _write(tmp_path, "nws", "events.jsonl.gz",
           gziplib.compress((json.dumps({"ingest_ts": now - 86400}) + "\n").encode()),
           age_h=0.0)

    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["age_h"] < 1
    assert v["late"] is False


def test_a_venue_with_nothing_readable_is_reported_not_dropped(tmp_path):
    """It used to vanish from the result entirely.

    A venue that is absent gets no stream_age_h series and cannot be late --
    so "0 late means nothing is late" was defeated by the venue disappearing
    rather than by it being on time.
    """
    d = tmp_path / "date=2026-09-02" / "venue=ghost"
    d.mkdir(parents=True)
    (d / "events.jsonl.gz.tmp").write_bytes(b"\x00partial")

    rows = eventlog.venue_freshness(tmp_path)
    assert [r["venue"] for r in rows] == ["ghost"]
    assert rows[0]["readable"] is False
    assert rows[0]["late"] is True          # undeclared => supervised


def test_a_file_deleted_between_the_scan_and_the_stat_is_still_reported(
        tmp_path, monkeypatch):
    """The SECOND way a venue could vanish, missed by the first fix.

    venue_freshness binds `chosen` while walking the directories and stat()s
    it in a later pass. compact_events._drop unlinks events.jsonl the moment
    its verified .gz exists, so a compaction landing in that window made the
    venue disappear from a concurrent sweep -- no age series, not late, and
    the doctor reporting "no event-log partitions yet" instead of a fault.
    """
    d = tmp_path / "date=2026-09-02" / "venue=nws"
    d.mkdir(parents=True)
    p = d / "events.jsonl"
    p.write_text(json.dumps({"ingest_ts": time.time()}) + "\n", encoding="utf-8")

    real_stat = pathlib.Path.stat
    calls = {"n": 0}

    def vanishing(self, *a, **kw):
        # Survive the size pass, disappear before the freshness pass.
        if self.name == "events.jsonl":
            calls["n"] += 1
            if calls["n"] > 1:
                raise FileNotFoundError(str(self))
        return real_stat(self, *a, **kw)

    monkeypatch.setattr(pathlib.Path, "stat", vanishing)
    rows = eventlog.venue_freshness(tmp_path)
    assert [r["venue"] for r in rows] == ["nws"]
    assert rows[0]["readable"] is False


def test_a_stray_file_named_like_a_partition_does_not_hide_its_venue(tmp_path):
    """The FOURTH route out of the list, still open after three were closed.

    `if not d.is_dir(): continue` sat ahead of the venue being recorded, so a
    stray regular file named `venue=nws` -- or a directory whose is_dir()
    returns False on a permission or handle race, which Path.is_dir()
    swallows -- dropped that venue entirely.
    """
    real = tmp_path / "date=2026-09-02" / "venue=kalshi_weather"
    real.mkdir(parents=True)
    (real / "events.jsonl").write_text(
        json.dumps({"ingest_ts": time.time()}) + "\n", encoding="utf-8")
    # A FILE where a partition directory should be.
    (tmp_path / "date=2026-09-02" / "venue=nws").write_bytes(b"not a dir")

    rows = {r["venue"]: r for r in eventlog.venue_freshness(tmp_path)}
    assert set(rows) == {"kalshi_weather", "nws"}
    assert rows["nws"]["readable"] is False
    assert rows["nws"]["late"] is True


def test_a_vanishing_file_does_not_abort_the_whole_sweep(tmp_path, monkeypatch):
    """exists() then stat() is two syscalls with a gap. An unlink landing in
    it raised FileNotFoundError out of venue_freshness entirely, which metrics
    swallowed into "no venues" -- losing every other venue's reading too."""
    for v in ("nws", "kalshi_weather"):
        d = tmp_path / "date=2026-09-02" / f"venue={v}"
        d.mkdir(parents=True)
        (d / "events.jsonl").write_text(
            json.dumps({"ingest_ts": time.time()}) + "\n", encoding="utf-8")

    real_stat = pathlib.Path.stat

    def vanishing(self, *a, **kw):
        if "kalshi_weather" in str(self) and self.name == "events.jsonl":
            raise FileNotFoundError(str(self))
        return real_stat(self, *a, **kw)

    monkeypatch.setattr(pathlib.Path, "stat", vanishing)
    rows = eventlog.venue_freshness(tmp_path)
    assert {r["venue"] for r in rows} == {"nws", "kalshi_weather"}
    assert next(r for r in rows if r["venue"] == "nws")["age_h"] < 1


def test_an_unreadable_venue_is_late_but_writes_no_age_series(tmp_path,
                                                              monkeypatch):
    """Infinity is honest in the return value and poison in the database --
    SQLite would store it and every panel and axis would inherit it."""
    d = tmp_path / "date=2026-09-02" / "venue=ghost"
    d.mkdir(parents=True)
    (d / "events.jsonl.gz.tmp").write_bytes(b"\x00partial")
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)

    out = metrics.sample_all()
    assert "stream_age_h.ghost" not in out
    assert out["streams_late"] == 1.0


def test_the_doctor_says_unreadable_rather_than_infinity(tmp_path, monkeypatch):
    from run import doctor

    d = tmp_path / "date=2026-09-02" / "venue=ghost"
    d.mkdir(parents=True)
    (d / "events.jsonl.gz.tmp").write_bytes(b"\x00partial")
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)

    c = doctor.check_streams()
    assert "unreadable" in c.detail and "inf" not in c.detail


@pytest.mark.parametrize("junk", ["events.jsonl.gz.tmp", "events.parquet"])
def test_a_non_partition_file_is_never_chosen(tmp_path, junk):
    """Compaction's in-flight temp file and its parquet output both sort
    newest by mtime, parse as nothing, and pushed the age back onto the
    mtime -- one of them reporting a NEGATIVE age."""
    now = time.time()
    _write(tmp_path, "nws", "events.jsonl",
           json.dumps({"ingest_ts": now - 30}) + "\n")
    _write(tmp_path, "nws", junk, b"\x00\x01binary", age_h=-1.0)

    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["age_s"] > 0
    assert v["from_mtime"] is False
    assert v["age_h"] == pytest.approx(30 / 3600, abs=0.01)


def test_the_newest_partition_is_chosen_by_DATE_not_mtime(tmp_path):
    """Compaction touches old files; the directory name says which day the
    events belong to and nothing can rewrite that."""
    now = time.time()
    _write(tmp_path, "nws", "events.jsonl",
           json.dumps({"ingest_ts": now - 30}) + "\n",
           day="2026-09-04")
    # An older day, re-gzipped a moment ago: newest mtime, oldest events.
    _write(tmp_path, "nws", "events.jsonl",
           json.dumps({"ingest_ts": now - 200000}) + "\n",
           day="2026-08-01", age_h=0.0)

    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["age_h"] == pytest.approx(30 / 3600, abs=0.01)


# ------------------------------------------------- cadence, not one threshold

@pytest.fixture()
def poll_feed(monkeypatch):
    """A DECLARED 30-minute poll venue.

    These tests used the real nws venue until 2026-09-16, when the weather
    logger that wrote it was removed. Same approach as `dormant` below: pin
    the behaviour against a venue declared here, not a real feed.
    """
    monkeypatch.setitem(eventlog.VENUE_CADENCE, "poll_feed",
                        {"driver": "poll", "every_s": 1800.0,
                         "supervised": True})
    return "poll_feed"


def test_a_poll_is_not_judged_as_a_stream(events, tmp_path, poll_feed):
    """A poll writes one short pass every 30 minutes.

    Twenty-five minutes of silence is that venue working exactly as designed.
    Under a stream's expectation it reads as dead.
    """
    events(poll_feed, event_age_h=25 / 60, mtime_age_h=25 / 60)
    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["driver"] == "poll"
    assert v["expected_every_s"] == 1800.0
    assert v["late"] is False


def test_a_poll_that_missed_two_intervals_is_late(events, tmp_path, poll_feed):
    events(poll_feed, event_age_h=1.2, mtime_age_h=1.2)
    assert eventlog.venue_freshness(tmp_path)[0]["late"] is True


def test_one_missed_pass_is_not_late(events, tmp_path, poll_feed):
    """The scheduler retries on its own; alerting on a single miss is noise."""
    events(poll_feed, event_age_h=0.7, mtime_age_h=0.7)
    assert eventlog.venue_freshness(tmp_path)[0]["late"] is False


@pytest.fixture()
def dormant(monkeypatch):
    """A DECLARED but unsupervised venue.

    These tests used parlayapi as the example until 2026-09-07, when the
    "algo - stream" task started supervising it and five of them failed at
    once. The behaviour under test -- an unsupervised venue is a configuration
    gap, not a fault -- is unchanged and still worth pinning, so it is pinned
    against a venue declared here rather than against whichever real feed
    happens to be unconfigured this month.
    """
    monkeypatch.setitem(eventlog.VENUE_CADENCE, "dormant_feed",
                        {"driver": "stream", "every_s": None,
                         "supervised": False})
    return "dormant_feed"


def test_parlayapi_is_unsupervised_again_now_that_algo_stream_is_retired():
    """The premise changed a second time, pinned so it cannot drift back
    silently in either direction.

    Player-prop tick history was write-once-or-lose-forever while
    install_tasks.ps1 registered "algo - stream" to start it (2026-09-07
    through 2026-09-15). That task is gone now -- run/stream.py retired,
    and BoardLive.ParlaySocket (its live-matching replacement since
    2026-09-11) does not write a durable event log -- so silence from this
    venue is configuration, not a fault, exactly like before 2026-09-07.
    """
    cad = eventlog.VENUE_CADENCE["parlayapi"]
    assert cad["supervised"] is False

    root = pathlib.Path(__file__).resolve().parents[1]
    installer = (root / "install_tasks.ps1").read_text(encoding="utf-8")
    # The task registration itself is gone -- a historical comment mentioning
    # "algo - stream" by name (explaining why it's absent) is expected and
    # fine, so this checks for the actual @{ Name = ... } entry, not the bare
    # string.
    assert '@{ Name = "algo - stream"' not in installer
    assert "-m run.stream" not in installer


def test_an_unsupervised_venue_is_never_late(events, tmp_path, dormant):
    """It is silent because nothing starts it, which is a configuration gap
    and not a fault. Flagging it hourly is how a check trains you to ignore
    it."""
    events(dormant, event_age_h=66.0, mtime_age_h=66.0)
    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["supervised"] is False
    assert v["late"] is False


def test_an_undeclared_venue_is_assumed_supervised(events, tmp_path):
    """A feed nobody wrote down is likelier forgotten than deliberate, so the
    default failure is a question rather than silence."""
    events("brand_new_feed", event_age_h=9.0, mtime_age_h=9.0)
    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["supervised"] is True and v["late"] is True


# ------------------------------------------------------------- the doctor

def test_the_doctor_names_the_late_venue(log, tmp_path, monkeypatch):
    from run import doctor

    log("nws", 0.01)
    log("kalshi_weather", 44.0)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)

    c = doctor.check_streams()
    assert c.status != doctor.OK
    assert "kalshi_weather" in c.detail and "44" in c.detail
    assert "1/2" in c.detail


def test_all_on_cadence_is_ok(log, tmp_path, monkeypatch):
    from run import doctor

    log("nws", 0.01)
    log("kalshi_weather", 0.02)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)
    assert doctor.check_streams().status == doctor.OK


def test_an_unsupervised_venue_is_reported_without_failing(log, tmp_path,
                                                           monkeypatch,
                                                           dormant):
    """It is named -- it should be visible that a feed is configured off --
    but it does not make the check red, because it will never go green."""
    from run import doctor

    log("nws", 0.01)
    log(dormant, 66.0)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)

    c = doctor.check_streams()
    assert c.status == doctor.OK
    assert "unsupervised" in c.detail and dormant in c.detail
    assert "1/1" in c.detail          # the dormant venue is not in the denominator


def test_a_port_check_would_not_catch_this(log, tmp_path, monkeypatch):
    """check_services probes ports; listening is not producing.

    Stated as a test because the two checks look redundant and are not: a
    bound socket writing nothing passes one and fails the other.
    """
    from run import doctor

    log("bound_but_silent", 30.0)     # undeclared => supervised by default
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)
    assert doctor.check_streams().status != doctor.OK


# ------------------------------------------------------------- the metric

def test_the_misleading_metric_name_is_gone():
    """`quotes_age_h` sat under a panel calling it the stream heartbeat."""
    assert "quotes_age_h" not in metrics.SAMPLES
    assert "odds_fetch_age_h" in metrics.SAMPLES


def test_stream_series_are_sampled_per_venue(log, tmp_path, monkeypatch):
    log("alpha", 0.01)
    log("beta", 40.0)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)

    out = metrics.sample_all()
    assert out["stream_age_h.alpha"] < 1
    assert out["stream_age_h.beta"] > 24
    assert out["streams_live"] == 1.0


def test_the_expected_interval_is_sampled_for_supervised_venues(log, tmp_path,
                                                                monkeypatch,
                                                                dormant,
                                                                poll_feed):
    """So a panel can show age against what THAT venue is meant to do."""
    log(poll_feed, 0.01)
    log(dormant, 66.0)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)

    out = metrics.sample_all()
    assert out[f"stream_expect_h.{poll_feed}"] == pytest.approx(0.5)
    # Absent, not zero: an unsupervised venue has no expectation, and a 0
    # would render as "expected every 0h", i.e. late always.
    assert f"stream_expect_h.{dormant}" not in out


# ------------------------------------------------------- the Grafana panel

def _panel(pid):
    import json
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1]
    d = json.loads((root / "deploy" / "grafana" / "dashboards" / "pipeline.json")
                   .read_text(encoding="utf-8"))
    return next(p for p in d["panels"] if p.get("id") == pid)


def test_the_venue_panel_takes_the_latest_value_per_name(log, tmp_path,
                                                         monkeypatch):
    """Not the latest of the whole family.

    `ts = (SELECT MAX(ts) FROM metrics WHERE name LIKE 'stream_age_h.%')`
    returns every venue only while one sweep writes them all at one shared
    timestamp -- which sample_all() does, so it is correct today and silently
    drops venues the moment that stops being true.
    """
    from shared import db

    log("nws", 0.01)
    log("kalshi_weather", 0.02)
    log("parlayapi", 66.0)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)
    for name, value in metrics.sample_all().items():
        # Deliberately staggered, one second apart, to break the family-wide
        # MAX(ts) that the per-name form survives.
        metrics.record(name, value, ts=time.time() + hash(name) % 60)

    rows = db.connect().execute(_panel(12)["targets"][0]["rawQueryText"]).fetchall()
    assert {r["venue"] for r in rows} == {"nws", "kalshi_weather", "parlayapi"}


def test_the_panel_labels_an_unsupervised_venue_rather_than_calling_it_late(
        log, tmp_path, monkeypatch, dormant):
    from shared import db

    log("nws", 0.01)
    log(dormant, 66.0)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)
    metrics.sample_all()

    state = {r["venue"]: r["state"] for r in db.connect().execute(
        _panel(12)["targets"][0]["rawQueryText"])}
    assert state[dormant] == "unsupervised"
    assert state["nws"] == "ok"


def test_the_stat_panel_counts_lateness_not_liveness():
    """A "streams live" stat sits at 2-of-3 forever while parlayapi is
    unconfigured, and a panel that is never green stops being read."""
    q = _panel(11)["targets"][0]["rawQueryText"]
    assert "streams_late" in q and "streams_live" not in q
    steps = _panel(11)["fieldConfig"]["defaults"]["thresholds"]["steps"]
    assert steps[0]["color"] == "green" and steps[0]["value"] is None
    assert any(s["color"] == "red" and s["value"] == 1 for s in steps)


def test_streams_late_ignores_a_venue_nothing_supervises(log, tmp_path,
                                                         monkeypatch, dormant):
    """streams_live counts an unstarted venue as quiet, which it is and always
    will be. streams_late is the series worth alerting on: an alert that never
    clears is one nobody reads."""
    log("nws", 0.01)
    log(dormant, 66.0)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)

    out = metrics.sample_all()
    assert out["streams_live"] == 1.0        # the dormant venue is quiet...
    assert out["streams_late"] == 0.0        # ...and that is not a fault


# ------------------------------------- the basename the Elixir lake writes

def test_a_venue_writing_matched_jsonl_is_visible(tmp_path):
    """THE FOUR-DAY BLIND SPOT.

    BoardLive.Archive (phx/board_live) writes matched.jsonl into this same
    date=/venue= tree. Every reader here looked for the literal basename
    events.jsonl, so from Python the busiest venue on the disk read as an
    EMPTY directory: infinitely old, `readable` False, which run/doctor.py
    renders as "unreadable".

    That silence was then taken as evidence. Three separate comments -- in
    install_tasks.ps1, run/doctor.py and shared/eventlog.py -- concluded the
    durable event log had no replacement at all, while it was writing 284MB a
    day. A check that cannot see a feed does not report a missing feed; it
    reports nothing, and nothing reads as fine.
    """
    d = tmp_path / "date=2026-09-15" / "venue=board_live"
    d.mkdir(parents=True)
    (d / "matched.jsonl").write_text(
        '{"at":"2026-09-15T14:29:08.455000Z","player":"x"}\n', encoding="utf-8")

    out = {v["venue"]: v for v in eventlog.venue_freshness(tmp_path)}
    assert "board_live" in out
    assert out["board_live"]["readable"] is True
    assert out["board_live"]["age_h"] < 1
    assert out["board_live"]["bytes"] > 0


def test_matched_jsonl_ages_from_mtime(tmp_path):
    """These rows carry `at`, not `ingest_ts`, so there is no timestamp for
    _last_ingest_ts to find and the reading falls back to the file's mtime.

    That fallback is the honest answer for a file being appended to right now,
    and it is why freshness can read this basename while replay() -- which
    orders by ingest_ts -- deliberately still cannot.
    """
    import os

    d = tmp_path / "date=2026-09-15" / "venue=board_live"
    d.mkdir(parents=True)
    p = d / "matched.jsonl"
    p.write_text('{"at":"2026-09-15T14:29:08.455000Z"}\n', encoding="utf-8")
    when = time.time() - 10 * 3600
    os.utime(p, (when, when))

    v = eventlog.venue_freshness(tmp_path)[0]
    assert v["from_mtime"] is True
    assert 9 < v["age_h"] < 11


def test_board_live_is_supervised_so_silence_is_a_fault(tmp_path):
    """Declared, not defaulted. An undeclared venue falls to DEFAULT_CADENCE,
    which happens to be supervised -- so this passed by luck before
    board_live was in the table, and would have kept passing if the entry were
    dropped. The entry is what makes a ten-hour hole raise rather than pass.
    """
    import os

    assert eventlog.VENUE_CADENCE["board_live"]["supervised"] is True

    d = tmp_path / "date=2026-09-15" / "venue=board_live"
    d.mkdir(parents=True)
    p = d / "matched.jsonl"
    p.write_text('{"at":"x"}\n', encoding="utf-8")
    when = time.time() - 10 * 3600          # the real 2026-09-15 outage
    os.utime(p, (when, when))

    assert eventlog.venue_freshness(tmp_path)[0]["late"] is True
