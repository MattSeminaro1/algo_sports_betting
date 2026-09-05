"""A stream's health is the age of what it WRITES, measured per venue.

Three things were being called "the stream" and they are not the same:

  pickem_bridge   captures PrizePicks traffic into accountstore
  the event log   kalshi_weather / nws / parlayapi, hive-partitioned JSONL
  `quotes`        written by an ON-DEMAND odds fetch in the UI -- not a
                  stream at all

The dashboard measured the third and titled it "the stream's heartbeat". At
the moment it would have read "silent 17 hours", kalshi_weather and nws had
both written 36 seconds earlier. A false alarm on the panel whose whole job is
to be believed.
"""

import time

import pytest

from shared import eventlog, metrics


@pytest.fixture()
def log(tmp_path):
    """An event log with venues of different ages."""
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


# ------------------------------------------------------------- the doctor

def test_the_doctor_names_the_quiet_venue(log, tmp_path, monkeypatch):
    from run import doctor

    log("live", 0.01)
    log("gone", 44.0)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)

    c = doctor.check_streams()
    assert c.status != doctor.OK
    assert "gone" in c.detail and "44" in c.detail
    assert "1/2" in c.detail


def test_all_live_is_ok(log, tmp_path, monkeypatch):
    from run import doctor

    log("a", 0.01)
    log("b", 0.02)
    monkeypatch.setattr(eventlog, "EVENTS_DIR", tmp_path)
    assert doctor.check_streams().status == doctor.OK


def test_a_port_check_would_not_catch_this(log, tmp_path, monkeypatch):
    """check_services probes ports; listening is not producing.

    Stated as a test because the two checks look redundant and are not: a
    bound socket writing nothing passes one and fails the other.
    """
    from run import doctor

    log("bound_but_silent", 30.0)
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
