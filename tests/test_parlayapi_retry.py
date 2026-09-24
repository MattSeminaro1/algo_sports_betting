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

import urllib.error

import pytest

from shared.feeds.parlayapi import ParlayClient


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
