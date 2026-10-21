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

    def __init__(self, per_book, events=True, listing=None):
        self.per_book = per_book        # {book: rows | Exception}
        self.events = events
        # The feed's own market keys, as /props/markets reports them. Defaults
        # to the one market _row() uses so run_all_parlay narrows the way it
        # does in production rather than silently taking the fallback path.
        self.listing = listing if listing is not None else ["batter_hits"]
        self.asked = []
        self.asked_markets = []
        self.quota = 999_000

    def list_events(self, sport_key):
        return [{"id": "e1"}] if self.events else []

    def prop_markets(self, sport_key):
        return [{"key": k} for k in self.listing]

    def props(self, sport_key, book, markets=None):
        self.asked.append(book)
        self.asked_markets.append(markets)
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


# ------------------------------------------- the narrowing is actually WIRED IN

def test_run_all_parlay_narrows_the_props_request(one_league, monkeypatch):
    """THE INTEGRATION, not the helper.

    feed_markets_for/3 has its own tests in test_props_narrowing.py and they all
    pass whether or not run_all_parlay ever calls it. The 5,000-row cap cost NFL
    492 of its 775 usable rows precisely because the request was unnarrowed, so
    what has to hold is that the league loop passes the list through -- and that
    the list contains the priced market and not the unpriced one.
    """
    c = FakeClient({"bet365": [_row()]},
                   listing=["batter_hits", "player_alternate_junk"])
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)

    match.run_all_parlay(books=["bet365"])

    assert c.asked_markets == [["batter_hits"]], \
        "the request was not narrowed, or carried a market MLB does not price"


def test_a_league_whose_listing_is_unreadable_still_gets_fetched(one_league,
                                                                 monkeypatch):
    """The fallback, end to end: markets=None is the old behaviour, and a
    degraded fetch beats losing the league. This is how the pre-existing
    FakeClient behaved before it learned prop_markets, which is how the path
    got exercised in the first place."""
    class NoListing(FakeClient):
        def prop_markets(self, sport_key):
            raise RuntimeError("listing unavailable")

    c = NoListing({"bet365": [_row()]})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)

    out = match.run_all_parlay(books=["bet365"])

    assert c.asked_markets == [[]], "it did not fall back to an unnarrowed call"
    assert out, "the league was lost because its market listing failed"


# ------------------------------------------------ daily.py --more-books

def test_the_scheduled_run_passes_more_books():
    """Turned on for the 17:00 report by the operator on 2026-10-20. Pinned
    here so it cannot be lost by an edit to the .cmd without a test noticing."""
    from pathlib import Path

    cmd = (Path(__file__).resolve().parent.parent / "run_daily.cmd").read_text()
    line = next(l for l in cmd.splitlines() if "-m batch_pickem.daily" in l)
    assert "--more-books" in line and "--force-match" in line


def test_more_books_is_off_by_default():
    """In daily.py itself: a manual run keeps DAILY_BOOKS unless asked --
    more books changes the plays, so the flag is the opt-in."""
    from batch_pickem import daily

    assert daily.report_books() == match.DAILY_BOOKS
    assert daily.report_books(False) == match.DAILY_BOOKS


def test_more_books_adds_the_extra_sportsbooks():
    from batch_pickem import daily

    books = daily.report_books(True)
    assert books[:3] == match.DAILY_BOOKS
    assert set(match.EXTRA_DAILY_BOOKS) <= set(books)
    assert len(books) == len(set(books)), "a book would be asked (and billed) twice"


def test_extra_books_are_not_dfs_apps():
    """index_props drops DFS apps as circular references, so asking for one
    would spend 3 credits a league on rows that are thrown away."""
    from shared.feeds.parlayapi import DFS_BOOKS

    assert not set(match.EXTRA_DAILY_BOOKS) & DFS_BOOKS
    assert not set(match.EXTRA_DAILY_BOOKS) & set(match.DAILY_BOOKS)


def test_out_writes_elsewhere_and_leaves_matched_latest_alone(one_league, monkeypatch):
    """A side-by-side comparison of two book sets must not replace the match
    the report and the closing-line snapshot read."""
    c = FakeClient({"bet365": [_row()]})
    monkeypatch.setattr("shared.feeds.parlayapi.ParlayClient", lambda: c)
    other = one_league / "cmp.jsonl"

    match.run_all_parlay(books=["bet365"], out=other)

    assert other.exists() and other.read_text().strip()
    assert not (one_league / "data" / "matched_latest.jsonl").exists()
