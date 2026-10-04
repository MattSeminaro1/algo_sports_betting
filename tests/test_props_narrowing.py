"""The 5,000-row cap, and the namespace trap in the obvious fix for it.

WHAT THE CAP ACTUALLY COST, measured on draftkings/americanfootball_nfl,
2026-10-04:

    unnarrowed:  5,000 rows, truncated, spread over 133 market keys. Of the 12
                 markets NFL maps, 4 were present; player_pass_yds,
                 player_rush_yds and player_reception_yds -- the three
                 highest-volume props on the board -- got ZERO rows.
    narrowed:      940 rows, NOT truncated, same 3 credits.

Per canonical market, usable rows before and after:

    player_reception_yds        92 -> 251      player_rush_yds      47 -> 135
    player_receptions           72 -> 212      player_sacks         11 ->  45
    player_pass_yds             21 ->  44      player_pass_tds       8 ->  26
    player_kicking_points       23 ->  36      player_pass_compl     9 ->  26
    TOTAL                      283 -> 775

So this was never "slightly incomplete coverage": the row budget was being spent
on 121 market keys this system does not price, and NFL's 7,956 board rows
produced 2 usable legs on 2026-10-02 because of it.

THE TRAP. /props' `markets` parameter matches the FEED's own spellings. The feed
quotes player_receiving_yards, player_rushing_yards, player_passing_yards and
player_passing_touchdowns; LEAGUE_MARKETS holds player_reception_yds,
player_rush_yds, player_pass_yds and player_pass_tds, and normalize_market/2
translates at index time. Passing `markets_for(league)` therefore returns a
clean, untruncated, confident response with the four biggest markets MISSING --
and nothing warns, which is strictly worse than the truncation. That wrong fix
was written first here and caught by measuring it.
"""

import pytest

from shared.feeds.parlayapi import ParlayClient


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("PARLAY_API_KEY", "test-key")
    return ParlayClient(api_key="test-key")


def _responder(monkeypatch, pages):
    """Serve /props from `pages`: {frozenset(markets) or None: (rows, truncated)}.

    Records every markets= value asked for, so a test can assert on the split.
    """
    asked = []

    def fake_get(self, path, **params):
        if path.endswith("/props/markets"):
            return params.pop("_listing", None) or [], {}
        mk = params.get("markets")
        key = frozenset(mk.split(",")) if mk else None
        asked.append(mk)
        rows, truncated = pages.get(key, ([], False))
        return rows, {"x-result-truncated": "true" if truncated else "false",
                      "x-result-row-count": str(len(rows))}

    monkeypatch.setattr(ParlayClient, "_get", fake_get)
    return asked


# ------------------------------------------------- the parameter reaches the API

def test_markets_are_sent_when_given(client, monkeypatch):
    asked = _responder(monkeypatch, {frozenset({"a", "b"}): ([{"x": 1}], False)})

    client.props("nfl", "draftkings", ["a", "b"])

    assert asked == ["a,b"], "the markets parameter never reached the request"


def test_no_markets_parameter_when_none_given(client, monkeypatch):
    # The fallback path: feed_markets_for returns [] when it cannot read the
    # listing, and an unnarrowed fetch is better than no fetch.
    asked = _responder(monkeypatch, {None: ([{"x": 1}], False)})

    client.props("nfl", "draftkings")

    assert asked == [None]


def test_an_empty_market_list_is_not_sent_as_an_empty_parameter(client,
                                                                monkeypatch):
    """`markets=` with nothing after it is a different request from no markets=
    at all, and the one time it matters is the fallback path."""
    asked = _responder(monkeypatch, {None: ([{"x": 1}], False)})

    client.props("nfl", "draftkings", [])

    assert asked == [None]


# ------------------------------------------------- truncation splits the request

def test_a_truncated_narrowed_call_is_split_and_the_halves_concatenated(
        client, monkeypatch):
    asked = _responder(monkeypatch, {
        frozenset({"a", "b", "c", "d"}): ([{"i": n} for n in range(9)], True),
        frozenset({"a", "b"}): ([{"i": "ab"}], False),
        frozenset({"c", "d"}): ([{"i": "cd"}], False),
    })

    rows = client.props("nfl", "draftkings", ["a", "b", "c", "d"])

    assert rows == [{"i": "ab"}, {"i": "cd"}], \
        "the split halves were not both fetched and joined"
    assert asked[0] == "a,b,c,d", "it did not try the whole list first"
    assert len(asked) == 3


def test_the_split_recurses_until_it_fits(client, monkeypatch):
    big = [{"i": n} for n in range(9)]
    _responder(monkeypatch, {
        frozenset({"a", "b", "c", "d"}): (big, True),
        frozenset({"a", "b"}): (big, True),
        frozenset({"a"}): ([{"i": "a"}], False),
        frozenset({"b"}): ([{"i": "b"}], False),
        frozenset({"c", "d"}): ([{"i": "cd"}], False),
    })

    rows = client.props("nfl", "draftkings", ["a", "b", "c", "d"])

    assert {r["i"] for r in rows} == {"a", "b", "cd"}


def test_a_single_market_that_truncates_is_reported_not_retried_forever(
        client, monkeypatch, capsys):
    """THE TERMINATION CONDITION. Halving stops at one key, and that one call
    coming back truncated is a real limit of the feed -- it has to surface as a
    warning rather than recurse or silently look complete."""
    asked = _responder(monkeypatch,
                       {frozenset({"a"}): ([{"i": 1}], True)})

    rows = client.props("nfl", "draftkings", ["a"])

    assert rows == [{"i": 1}]
    assert len(asked) == 1, "it split a single-market list"
    assert "TRUNCATED" in capsys.readouterr().out


def test_an_unnarrowed_truncation_still_warns(client, monkeypatch, capsys):
    _responder(monkeypatch, {None: ([{"i": 1}], True)})

    client.props("nfl", "draftkings")

    out = capsys.readouterr().out
    assert "TRUNCATED" in out
    assert "ALL markets" in out, "the warning did not say the call was unnarrowed"


def test_an_untruncated_call_does_not_warn(client, monkeypatch, capsys):
    _responder(monkeypatch, {frozenset({"a"}): ([{"i": 1}], False)})

    client.props("nfl", "draftkings", ["a"])

    assert "TRUNCATED" not in capsys.readouterr().out


# ------------------------------------------------- the namespace, which is the bug

class TestFeedMarketsForSpeaksTheFeedsNamespace:
    """The half that makes narrowing safe rather than harmful."""

    class Client:
        def __init__(self, listing):
            self._listing = listing

        def prop_markets(self, sport_key):
            return [{"key": k} for k in self._listing]

    def test_a_feed_alias_is_requested_under_the_feeds_own_name(self):
        """player_receiving_yards normalises to player_reception_yds. The MAP
        holds the latter; the REQUEST has to carry the former, or the biggest
        NFL market comes back empty with no warning."""
        from batch_pickem.match import feed_markets_for

        got = feed_markets_for(
            self.Client(["player_receiving_yards", "player_nonsense"]),
            "NFL", "americanfootball_nfl")

        assert "player_receiving_yards" in got
        assert "player_nonsense" not in got

    def test_the_canonical_spelling_is_kept_too_when_the_feed_offers_it(self):
        """Both spellings appear in the live listing -- the feed emitted three
        names for one WNBA market inside 35 seconds. Asking for every spelling
        it actually offers is how a rename stops being a silent outage."""
        from batch_pickem.match import feed_markets_for

        got = feed_markets_for(
            self.Client(["player_receiving_yards", "player_reception_yds"]),
            "NFL", "americanfootball_nfl")

        assert set(got) == {"player_receiving_yards", "player_reception_yds"}

    def test_strikeouts_survives_needing_a_line_to_normalise(self):
        """player_strikeouts is TWO markets split by the line, so
        normalize_market(key, None) answers None and the key would be dropped --
        taking every MLB strikeout prop with it."""
        from batch_pickem.match import feed_markets_for

        got = feed_markets_for(self.Client(["player_strikeouts"]),
                               "MLB", "baseball_mlb")

        assert got == ["player_strikeouts"]

    def test_an_unreadable_listing_falls_back_to_no_narrowing(self):
        """A degraded fetch beats no fetch: [] means props() omits markets= and
        behaves exactly as it did before, truncation warning included."""
        from batch_pickem.match import feed_markets_for

        class Broken:
            def prop_markets(self, sport_key):
                raise RuntimeError("listing unavailable")

        assert feed_markets_for(Broken(), "NFL", "americanfootball_nfl") == []

    def test_a_league_that_prices_nothing_asks_for_nothing(self):
        from batch_pickem.match import feed_markets_for

        assert feed_markets_for(self.Client(["player_receptions"]),
                                "NOT_A_LEAGUE", "nope") == []

    def test_every_returned_key_is_one_the_feed_listed(self):
        """It must never invent a key. A market the feed does not offer is at
        best ignored and at worst changes how the request is interpreted."""
        from batch_pickem.match import feed_markets_for

        listing = ["player_receiving_yards", "player_receptions",
                   "player_alternate_nonsense"]
        got = feed_markets_for(self.Client(listing), "NFL",
                               "americanfootball_nfl")

        assert set(got) <= set(listing)

    def test_the_result_is_deduplicated(self):
        from batch_pickem.match import feed_markets_for

        got = feed_markets_for(
            self.Client(["player_receptions", "player_receptions"]),
            "NFL", "americanfootball_nfl")

        assert got == ["player_receptions"]
