"""Every book is asked for every league -- no single book gates a sport.

WHAT THE PROBE COST. run_all_parlay used to ask books[0] alone and skip the
league entirely if that one call came back empty or failed, so one book
decided whether a whole sport got looked at.

  * 2026-09-23: a single 503 on bet365 discarded MLB's 7,525 board rows for
    the day. (Also fixed at the client -- see test_parlayapi_retry.py.)
  * Measured the same evening across every configured league:

        league  bet365  draftkings  fanatics
        MLB       4642        4881      1764
        WNBA       268         466         0
        NBA          0          41         0   <- skipped every day
        NHL          0           7        -1   <- skipped every day

    NBA and NHL were dropped daily because the probe book had nothing while
    another book did.

The thrift it bought -- 3 credits instead of 9 on a dormant league -- was
sized for the 1,000/month free tier. On 1,000,000/month the whole daily match
is ~45 credits.
"""

import pytest

from batch_pickem import match


class FakeClient:
    """Only what run_all_parlay calls."""

    def __init__(self, per_book, events=True):
        self.per_book = per_book        # {book: rows | Exception}
        self.events = events
        self.asked = []
        self.quota = 999_000

    def list_events(self, sport_key):
        return [{"id": "e1"}] if self.events else []

    def props(self, sport_key, book):
        self.asked.append(book)
        val = self.per_book.get(book, [])
        if isinstance(val, Exception):
            raise val
        return val


def _row(player="A Player"):
    return {"player": player, "market_key": "batter_hits", "line": 0.5,
            "over_price": -110, "under_price": -110, "bookmaker": "b",
            "commence_time": "2099-01-01T00:00:00Z"}


@pytest.fixture
def one_league(monkeypatch, tmp_path):
    monkeypatch.setattr(match, "LEAGUES", {"MLB": {"sport_key": "baseball_mlb"}})
    monkeypatch.setattr(match, "load_board", lambda league="MLB": [
        {"player_display_name": "A Player", "stat_type": "Hits",
         "line_score": 0.5, "odds_type": "standard", "league": "MLB"}])
    monkeypatch.setattr(match, "ROOT", tmp_path)
    (tmp_path / "data").mkdir(exist_ok=True)
    return tmp_path


# THE HEADLINE. bet365 empty must no longer hide a league that DraftKings has.
def test_a_league_survives_the_first_book_being_empty(one_league, monkeypatch):
    c = FakeClient({"bet365": [], "draftkings": [_row()], "fanatics": []})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)

    match.run_all_parlay(books=["bet365", "draftkings", "fanatics"])

    assert c.asked == ["bet365", "draftkings", "fanatics"], \
        "it stopped after the first book"


def test_a_league_survives_the_first_book_failing(one_league, monkeypatch):
    c = FakeClient({"bet365": RuntimeError("HTTP 503"),
                    "draftkings": [_row()], "fanatics": []})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)

    out = match.run_all_parlay(books=["bet365", "draftkings", "fanatics"])

    assert c.asked == ["bet365", "draftkings", "fanatics"]
    assert out, "a failure on one book lost the whole league"


def test_every_book_is_asked_even_when_the_first_succeeds(one_league, monkeypatch):
    c = FakeClient({"bet365": [_row()], "draftkings": [_row("B")],
                    "fanatics": [_row("C")]})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)

    match.run_all_parlay(books=["bet365", "draftkings", "fanatics"])

    assert c.asked == ["bet365", "draftkings", "fanatics"]


# A league nobody prices is still skipped -- that outcome was never the
# problem, only the fact that a FAILURE looked identical to it.
def test_a_genuinely_empty_league_is_still_skipped(one_league, monkeypatch, capsys):
    c = FakeClient({"bet365": [], "draftkings": [], "fanatics": []})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)

    out = match.run_all_parlay(books=["bet365", "draftkings", "fanatics"])

    assert out == []
    assert "no props from any of" in capsys.readouterr().out


# AN ERROR MUST NOT READ LIKE A DORMANT LEAGUE. Both printed the same
# sentence, which is how MLB vanished without anyone noticing.
def test_every_book_failing_is_loud_and_distinct(one_league, monkeypatch, capsys):
    boom = RuntimeError("HTTP 503 props_temporarily_busy")
    c = FakeClient({"bet365": boom, "draftkings": boom, "fanatics": boom})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)

    out = match.run_all_parlay(books=["bet365", "draftkings", "fanatics"])

    err = capsys.readouterr().err
    assert out == []
    assert "SKIPPED" in err and "every book failed" in err
    assert "missing from today's match" in err


def test_a_partial_failure_names_the_missing_book(one_league, monkeypatch, capsys):
    c = FakeClient({"bet365": RuntimeError("HTTP 503"),
                    "draftkings": [_row()], "fanatics": [_row("B")]})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)

    match.run_all_parlay(books=["bet365", "draftkings", "fanatics"])

    assert "continuing WITHOUT bet365" in capsys.readouterr().err


# The free /events gate still earns its place: it costs 0 credits and a league
# with no fixtures cannot have props.
def test_no_events_still_skips_before_spending_anything(one_league, monkeypatch):
    c = FakeClient({"bet365": [_row()]}, events=False)
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)

    match.run_all_parlay(books=["bet365", "draftkings", "fanatics"])

    assert c.asked == [], "credits were spent on a league with no fixtures"


def test_the_book_order_is_no_longer_load_bearing(one_league, monkeypatch):
    """Reversing the list must change nothing but the order asked."""
    a = FakeClient({"bet365": [], "draftkings": [_row()], "fanatics": []})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: a)
    first = match.run_all_parlay(books=["bet365", "draftkings", "fanatics"])

    b = FakeClient({"bet365": [], "draftkings": [_row()], "fanatics": []})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: b)
    second = match.run_all_parlay(books=["fanatics", "draftkings", "bet365"])

    assert len(first) == len(second)
