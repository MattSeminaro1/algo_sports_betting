"""Retrying the errors that ask to be retried.

THE COST OF NOT DOING THIS, measured: on 2026-09-23 the 17:00 batch lost its
entire MLB slate -- 7,525 board rows, plus NBA and NHL -- to one response:

    bet365: ParlayAPI /sports/baseball_mlb/props -> HTTP 503
      {"error":"props_temporarily_busy",
       "detail":"The props board is being rebuilt under load.
                 Retry in a couple of seconds."}
    MLB: no props from bet365, skipping (3 credits spent, 6 saved)

run_all_parlay probes ONE book before committing credits to a league, so a
single transient failure at one instant discarded the whole sport for the day.
The response asked to be retried; nothing did.
"""

import http.client
import urllib.error

import pytest

import shared.feeds.parlayapi as _papi
from shared.feeds.parlayapi import ParlayClient

_papi._RealClient = ParlayClient


class FakeHTTPError(urllib.error.HTTPError):
    def __init__(self, code, body=b"{}"):
        super().__init__("http://x", code, "err", {}, None)
        self._body = body

    def read(self):
        return self._body


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("PARLAY_API_KEY", "test-key")
    c = ParlayClient(api_key="test-key")
    monkeypatch.setattr("time.sleep", lambda _s: None)   # no real backoff
    return c


def _urlopen_script(responses):
    """Each call pops one item: an Exception to raise, or bytes to return."""
    calls = {"n": 0}

    class Resp:
        def __init__(self, body):
            self._body = body
            self.headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return self._body

    def fake(req, timeout=None):
        i = calls["n"]
        calls["n"] += 1
        item = responses[min(i, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return Resp(item)

    return fake, calls


# THE EXACT FAILURE. A 503 that recovers on the second attempt must return
# data, not an empty league.
def test_a_503_is_retried_and_recovers(client, monkeypatch):
    busy = FakeHTTPError(503, b'{"error":"props_temporarily_busy"}')
    fake, calls = _urlopen_script([busy, b'[{"player":"X"}]'])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    data, _headers = client._get("/sports/baseball_mlb/props")

    assert data == [{"player": "X"}]
    assert calls["n"] == 2, "it did not retry"


def test_several_transient_failures_still_recover(client, monkeypatch):
    busy = FakeHTTPError(503)
    fake, calls = _urlopen_script([busy, busy, busy, b"[]"])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    data, _ = client._get("/sports/baseball_mlb/props")

    assert data == []
    assert calls["n"] == 4


def test_it_gives_up_rather_than_retrying_forever(client, monkeypatch):
    fake, calls = _urlopen_script([FakeHTTPError(503)])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    with pytest.raises(RuntimeError, match="503"):
        client._get("/sports/baseball_mlb/props")

    assert calls["n"] == ParlayClient._RETRY_ATTEMPTS


# A REFUSAL IS NOT A HICCUP. A bad key or an unknown sport answers the same
# way however many times it is asked, and retrying wastes the batch's time
# while telling it nothing new.
@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
def test_a_4xx_is_not_retried(client, monkeypatch, code):
    fake, calls = _urlopen_script([FakeHTTPError(code)])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    with pytest.raises(RuntimeError):
        client._get("/sports/nope/props")

    assert calls["n"] == 1, f"HTTP {code} was retried"


@pytest.mark.parametrize("code", [429, 500, 502, 503, 504])
def test_the_transient_codes_are_retried(client, monkeypatch, code):
    fake, calls = _urlopen_script([FakeHTTPError(code), b"[]"])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    client._get("/sports/baseball_mlb/props")

    assert calls["n"] == 2, f"HTTP {code} was not retried"


def test_a_network_error_is_retried_too(client, monkeypatch):
    fake, calls = _urlopen_script([urllib.error.URLError("boom"), b"[]"])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    client._get("/sports/baseball_mlb/props")

    assert calls["n"] == 2


def test_a_first_time_success_does_not_sleep(client, monkeypatch):
    slept = []
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    fake, calls = _urlopen_script([b"[]"])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    client._get("/sports/baseball_mlb/props")

    assert calls["n"] == 1 and slept == []


# EVERY ENDPOINT, not only the one that happened to hurt. /events and /scores
# feed run/sync_games.py, where the same 503 would silently drop a league's
# fixtures for the day.
def test_the_retry_covers_events_and_scores(client, monkeypatch):
    for method, arg in (("list_events", "icehockey_nhl"),
                        ("scores", "icehockey_nhl")):
        fake, calls = _urlopen_script([FakeHTTPError(503), b"[]"])
        monkeypatch.setattr("urllib.request.urlopen", fake)

        assert getattr(client, method)(arg) == []
        assert calls["n"] == 2, f"{method} did not retry"


# ------------------------------------------------- the read timeout, 2026-10-02

# THE SECOND TIME THIS COST A SLATE, through the gap the first fix left.
#
# 17:00:03 the board scraped clean (31,027 projections) and MLB matched 1,875
# props. Then the next league's /props read timed out at 90s and the process died
# at 17:05:46 -- no report, no push, no matched_latest.jsonl. WNBA, NFL, NBA, NHL
# and CFB were all still ahead of it, NFL's 7,829 and CFB's 8,165 board rows
# among them.
#
# The reason it escaped the retry written above for exactly this class of problem
# is a hierarchy detail: urllib passes the bare socket TimeoutError through, and
# while both it and URLError are OSErrors, TimeoutError is NOT a URLError. So
# `except urllib.error.URLError` never saw it, zero of the four attempts ran, and
# it then also sailed past match.run_all_parlay's `except RuntimeError`.


def test_a_read_timeout_is_retried_and_recovers(client, monkeypatch):
    fake, calls = _urlopen_script([TimeoutError("The read operation timed out"),
                                   b'[{"player":"X"}]'])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    data, _ = client._get("/sports/baseball_mlb/props")

    assert data == [{"player": "X"}]
    assert calls["n"] == 2, "a read timeout was not retried"


def test_a_timeout_is_not_a_urlerror_which_is_why_it_escaped(client):
    """Pinning the hierarchy fact the bug rested on, so that collapsing these
    two clauses back into one cannot quietly restore it."""
    assert not issubclass(TimeoutError, urllib.error.URLError)
    assert issubclass(TimeoutError, OSError)


def test_a_persistent_timeout_raises_RuntimeError_not_TimeoutError(client,
                                                                   monkeypatch):
    """The type matters as much as the retry.

    match.run_all_parlay catches RuntimeError per book to demote a failing
    league to "missing from today's match". A TimeoutError reaching it is
    uncaught and kills the run before any report is written, which is what
    turned one slow league into a lost evening.
    """
    fake, calls = _urlopen_script([TimeoutError("timed out")])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    with pytest.raises(RuntimeError, match="timed out"):
        client._get("/sports/baseball_mlb/props")

    assert calls["n"] == 4, "it gave up before exhausting its attempts"


# 2026-10-21 13:34: poll_board died on a bare http.client.IncompleteRead -- the
# server dropped the connection after the headers. Not an OSError at all, so
# neither the URLError nor the TimeoutError clause saw it.
@pytest.mark.parametrize("exc", [
    http.client.IncompleteRead(b""),
    http.client.RemoteDisconnected("Remote end closed connection"),
    ConnectionResetError(10054, "connection reset by peer"),
])
def test_a_connection_dropped_mid_response_is_retried(client, monkeypatch, exc):
    fake, calls = _urlopen_script([exc, b'[{"player":"X"}]'])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    data, _ = client._get("/sports/baseball_mlb/events")

    assert data == [{"player": "X"}]
    assert calls["n"] == 2, f"{type(exc).__name__} was not retried"


def test_a_persistent_dropped_connection_raises_RuntimeError(client, monkeypatch):
    fake, calls = _urlopen_script([http.client.IncompleteRead(b"")])
    monkeypatch.setattr("urllib.request.urlopen", fake)

    with pytest.raises(RuntimeError, match="connection dropped"):
        client._get("/sports/baseball_mlb/events")

    assert calls["n"] == 4


def test_one_slow_league_no_longer_takes_the_others_with_it(monkeypatch, tmp_path):
    """The end-to-end property, through BOTH layers that failed.

    MLB is first in LEAGUES and WNBA second, which is the shape of the real
    failure: the first league answered and the second hung. This drives the real
    ParlayClient with urlopen timing out for one sport key only, so it exercises
    the conversion in _get AND run_all_parlay's per-book handling together --
    patching a fake client that raises RuntimeError itself would pass with or
    without the fix, since that clause already caught RuntimeError.
    """
    import shared.feeds.parlayapi as papi
    from batch_pickem import match

    slow = "basketball_wnba"
    asked = []

    class Resp:
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'[{"player":"X","market":"m","over":-110,"under":-110}]'

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        asked.append(url)
        if slow in url and "/props" in url:
            raise TimeoutError("The read operation timed out")
        return Resp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    monkeypatch.setattr(papi, "ParlayClient",
                        lambda *a, **kw: papi._RealClient(api_key="test-key"))
    monkeypatch.setattr(match, "ROOT", tmp_path)
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(match, "load_board",
                        lambda league=None, **kw: [{"player": "X"}])
    monkeypatch.setattr(match, "match_board", lambda rows, idx: list(rows))
    monkeypatch.setattr(match, "asdict", dict)

    matched = match.run_all_parlay(books=["bet365"])

    assert any(slow in u and "/props" in u for u in asked),         "the slow league was never attempted"
    assert sum(1 for u in asked if "/props" in u) > 4,         "run_all_parlay stopped at the slow league instead of moving on"
    assert matched, "every league was lost to the one that timed out"
