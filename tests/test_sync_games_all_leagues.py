"""Every configured league gets a schedule, not just MLB.

Before this, `games` held MLB and nothing else, so 100% of NFL, WNBA, CFB, NBA
and NHL board rows carried no game_id. That is upstream of everything that
needs to know WHICH game a prop belongs to: telling two props apart on a
doubleheader, applying a same-game correlation, and grading at all once an
outcome feed exists for a league.

WHAT THIS DOES NOT CLAIM. ParlayAPI's /scores carries TEAM scores, not player
box scores, so none of this grades a player prop. `outcomes` is still MLB-only.
These tests are about linkage.
"""

import time

import pytest

from run import sync_games
from shared import boardstore, db, identity

NFL = "NFL"
KICKOFF = "2026-09-25T00:15:00Z"


class FakeParlay:
    """Only the two methods sync_parlay_league calls."""

    def __init__(self, events=None, scores=None, fail=()):
        self._events = events or []
        self._scores = scores or []
        self._fail = fail

    def list_events(self, sport_key):
        if "events" in self._fail:
            raise RuntimeError("ParlayAPI /events -> HTTP 503")
        return self._events

    def scores(self, sport_key):
        if "scores" in self._fail:
            raise RuntimeError("ParlayAPI /scores -> HTTP 503")
        return self._scores


def _event(eid="evt1", home="Green Bay Packers", away="Atlanta Falcons",
           when=KICKOFF, **extra):
    return {"id": eid, "home_team": home, "away_team": away,
            "commence_time": when, **extra}


def test_a_league_with_no_mlb_api_still_gets_its_games():
    res = sync_games.sync_parlay_league(
        NFL, "americanfootball_nfl",
        client=FakeParlay(events=[_event()]), verbose=False)

    assert res["games"] == 1
    row = db.connect().execute(
        "SELECT league, home_team_id, away_team_id, status FROM games"
    ).fetchone()
    assert row["league"] == NFL
    assert row["status"] == "scheduled"


# /events lists what is still to come; /scores what has finished. A sync that
# read only one would either never mark anything final or leave tomorrow's
# board nothing to link to.
def test_events_and_scores_are_unioned_not_chosen_between():
    res = sync_games.sync_parlay_league(
        NFL, "americanfootball_nfl",
        client=FakeParlay(
            events=[_event("upcoming")],
            scores=[_event("finished", home="Chicago Bears",
                           away="Detroit Lions", completed=True)]),
        verbose=False)

    assert res["games"] == 2
    assert res["final"] == 1


def test_the_scores_view_wins_the_merge_so_a_game_can_go_final():
    """One event in both feeds is ONE game, and `completed` must survive."""
    res = sync_games.sync_parlay_league(
        NFL, "americanfootball_nfl",
        client=FakeParlay(events=[_event("same")],
                          scores=[_event("same", completed=True)]),
        verbose=False)

    assert res["games"] == 1
    assert res["final"] == 1
    assert db.connect().execute(
        "SELECT status FROM games").fetchone()["status"] == "final"


def test_a_failing_endpoint_does_not_lose_the_other_one():
    res = sync_games.sync_parlay_league(
        NFL, "americanfootball_nfl",
        client=FakeParlay(events=[_event()], fail=("scores",)),
        verbose=False)

    assert res["games"] == 1


def test_an_event_missing_teams_or_time_is_skipped_not_invented():
    res = sync_games.sync_parlay_league(
        NFL, "americanfootball_nfl",
        client=FakeParlay(events=[
            {"id": "a", "home_team": "X"},
            {"id": "b", "away_team": "Y", "commence_time": KICKOFF},
            _event("good"),
        ]), verbose=False)

    assert res["games"] == 1
    assert res["skipped"] == 2


def test_re_running_creates_no_duplicate():
    client = FakeParlay(events=[_event()])
    sync_games.sync_parlay_league(NFL, "americanfootball_nfl",
                                  client=client, verbose=False)
    sync_games.sync_parlay_league(NFL, "americanfootball_nfl",
                                  client=client, verbose=False)

    assert db.connect().execute(
        "SELECT COUNT(*) c FROM games").fetchone()["c"] == 1


# MLB MUST NOT COME FROM HERE. Its game_ids are what `outcomes` resolves to,
# and a second creator is how one game ends up with two ids -- the failure
# run/merge_teams.py exists to repair.
def test_mlb_is_never_synced_from_parlayapi():
    assert "MLB" not in sync_games.parlay_leagues()
    assert sync_games.parlay_leagues(), "every other league should be covered"


def test_every_prop_league_also_has_a_schedule():
    """The schedule map must not be NARROWER than the prop map."""
    from batch_pickem.league_markets import LEAGUES

    covered = set(sync_games.parlay_leagues()) | {"MLB"}
    assert set(LEAGUES) <= covered, (
        f"{set(LEAGUES) - covered} can be priced but not located")


# SCHEDULE COVERAGE IS DELIBERATELY WIDER THAN PROP COVERAGE. PrizePicks posts
# tennis, esports and UFC that no book prices for us, and those rows still
# need to know which match they belong to.
def test_the_schedule_map_reaches_past_the_prop_map():
    from batch_pickem.league_markets import LEAGUES

    extra = set(sync_games.SCHEDULE_SPORTS) - set(LEAGUES)
    assert {"TENNIS", "SOCCER", "CS2", "UFC"} <= extra


def test_a_league_can_span_several_competitions():
    """PrizePicks files MLS, NWSL and internationals all under SOCCER."""
    assert len(sync_games.SCHEDULE_SPORTS["SOCCER"]) > 1

    res = sync_games.sync_parlay_league(
        "SOCCER", ["soccer_a", "soccer_b"],
        client=FakeParlay(events=[_event("one", home="Seattle Sounders",
                                         away="Real Salt Lake")]),
        verbose=False)
    # Two keys, the same fake payload from each -- one event id, one game.
    assert res["games"] == 1


def test_one_dead_competition_does_not_cost_the_league_the_rest():
    class Flaky(FakeParlay):
        def list_events(self, sport_key):
            if sport_key == "dead":
                raise RuntimeError("ParlayAPI /events -> HTTP 404")
            return self._events

        def scores(self, sport_key):
            return []

    res = sync_games.sync_parlay_league(
        "SOCCER", ["dead", "alive"],
        client=Flaky(events=[_event()]), verbose=False)

    assert res["games"] == 1


# ---------------------------------------------------------------------------
# PERIOD LINES ARE THE SAME GAME.
# ---------------------------------------------------------------------------

def test_a_period_league_row_links_to_the_full_games_schedule():
    """NFL1H is a market on a game the schedule lists under NFL."""
    sync_games.sync_parlay_league(
        NFL, "americanfootball_nfl",
        client=FakeParlay(events=[_event(home="Green Bay Packers",
                                         away="Atlanta Falcons")]),
        verbose=False)
    # Teach the crosswalk both abbreviations, the way a real board row does.
    identity.resolve_team("prizepicks", NFL, "Green Bay Packers", "GB")
    identity.resolve_team("prizepicks", NFL, "Atlanta Falcons", "ATL")

    rows = [{
        "projection_id": "p1", "player_display_name": "A Passer",
        "stat_type": "Pass Yards", "line_score": 120.5, "odds_type": "standard",
        "league": "NFL1H", "player_team": "GB", "description": "ATL",
        "start_time": KICKOFF, "status": "pre_game",
    }]
    boardstore.upsert(rows, source="scrape", observed_ts=time.time())

    got = db.connect().execute(
        "SELECT league, game_id FROM board WHERE projection_id='p1'"
    ).fetchone()
    assert got["league"] == "NFL1H", "the row keeps its own league"
    assert got["game_id"] is not None, (
        "a first-half row must link to the full game's schedule entry")


def test_the_base_league_rule_is_the_shared_one():
    from shared import leagues

    assert leagues.base_league("NFL1H") == "NFL"
    assert leagues.base_league("MLBLIVE") == "MLB"
    assert leagues.base_league("WNBA1Q") == "WNBA"
    assert leagues.base_league("NFL") == "NFL"


# THE OPPONENT CARRIES THE PERIOD TOO. All 328 NFL1H rows on the live board
# failed here: `description` is "ATL 1st Half", which matches no team.
def test_the_period_label_is_stripped_from_the_opponent():
    from shared import leagues

    assert leagues.base_opponent("ATL 1st Half") == "ATL"
    assert leagues.base_opponent("NYY 1st Inning") == "NYY"
    assert leagues.base_opponent("LAL 1Q") == "LAL"
    assert leagues.base_opponent("BOS 1+2+3 Innings") == "BOS"
    assert leagues.base_opponent("ATL") == "ATL"
    assert leagues.base_opponent(None) == ""


# STRIPPED FROM THE END, NOT TAKEN FROM THE FRONT. Taking the leading token
# handles "ATL 1st Half" and destroys "Team Liquid MAPS 1-2" -> "Team" --
# and esports and tennis are exactly where the multi-word names are.
def test_a_multi_word_name_survives_its_market_suffix():
    from shared import leagues

    assert leagues.base_opponent("Team Liquid MAPS 1-2") == "Team Liquid"
    assert leagues.base_opponent("Paper Rex MAP 1") == "Paper Rex"
    assert leagues.base_opponent("100 Thieves MAP 3") == "100 Thieves"
    assert leagues.base_opponent("Darya Astakhova 1st Set") == "Darya Astakhova"


def test_an_ordinary_name_is_never_trimmed():
    from shared import leagues

    for name in ("Team Liquid", "Real Salt Lake", "Aleksandr Shevchenko",
                 "100 Thieves", "PDX/GSV", "ATL"):
        assert leagues.base_opponent(name) == name


def test_a_period_row_with_a_suffixed_opponent_links():
    sync_games.sync_parlay_league(
        NFL, "americanfootball_nfl",
        client=FakeParlay(events=[_event()]), verbose=False)
    identity.resolve_team("prizepicks", NFL, "Green Bay Packers", "GB")
    identity.resolve_team("prizepicks", NFL, "Atlanta Falcons", "ATL")

    boardstore.upsert([{
        "projection_id": "p2", "player_display_name": "A Passer",
        "stat_type": "Pass Yards", "line_score": 120.5,
        "odds_type": "standard", "league": "NFL1H", "player_team": "GB",
        "description": "ATL 1st Half", "start_time": KICKOFF,
        "status": "pre_game",
    }], source="scrape", observed_ts=time.time())

    assert db.connect().execute(
        "SELECT game_id FROM board WHERE projection_id='p2'"
    ).fetchone()["game_id"] is not None


# A SEASON TOTAL IS NOT A GAME. NFLSZN survives base_league() as NFL, so
# without an explicit refusal it would link to whichever fixture started at
# the right moment and carry a season-long number into one game's analysis.
def test_a_season_long_prop_links_to_no_game():
    from shared import leagues

    assert leagues.is_season_league("NFLSZN")
    assert leagues.is_season_league("NBASZN")
    assert not leagues.is_season_league("NFL1H")
    assert not leagues.is_season_league("NFL")

    sync_games.sync_parlay_league(
        NFL, "americanfootball_nfl",
        client=FakeParlay(events=[_event()]), verbose=False)
    identity.resolve_team("prizepicks", NFL, "Green Bay Packers", "GB")
    identity.resolve_team("prizepicks", NFL, "Atlanta Falcons", "ATL")

    boardstore.upsert([{
        "projection_id": "p3", "player_display_name": "A Passer",
        "stat_type": "Pass Yards", "line_score": 4500.5,
        "odds_type": "standard", "league": "NFLSZN", "player_team": "GB",
        "description": "ATL Season", "start_time": KICKOFF,
        "status": "pre_game",
    }], source="scrape", observed_ts=time.time())

    assert db.connect().execute(
        "SELECT game_id FROM board WHERE projection_id='p3'"
    ).fetchone()["game_id"] is None


# 2026-10-30 and 10-31: statsapi.mlb.com failed DNS, the MLB half raised out
# of run(), and every league after it went unsynced -- NBA/NHL board rows fell
# from ~100% linked to 0%. One source down must not cost the others.
def test_an_mlb_outage_does_not_skip_the_other_leagues(monkeypatch):
    class DeadMLB:
        def schedule(self, date):
            raise RuntimeError("MLB API unreachable")

    synced = []

    def fake_parlay(league, sk, client=None, verbose=True):
        synced.append(league)
        return {"league": league, "games": 1, "skipped": 0, "final": 0}

    from shared.feeds import espn
    monkeypatch.setattr(sync_games, "MLBStats", DeadMLB)
    monkeypatch.setattr(sync_games, "parlay_leagues",
                        lambda: {"NBA": ["basketball_nba"],
                                 "NHL": ["icehockey_nhl"]})
    monkeypatch.setattr(sync_games, "sync_parlay_league", fake_parlay)
    monkeypatch.setattr(espn, "SPORT_PATHS", {})

    with pytest.raises(RuntimeError, match="MLB"):
        sync_games.run(verbose=False)
    assert synced == ["NBA", "NHL"]


def test_one_failing_league_does_not_skip_the_next(monkeypatch):
    synced = []

    def flaky(league, sk, client=None, verbose=True):
        if league == "NBA":
            raise OSError("getaddrinfo failed")
        synced.append(league)
        return {"league": league, "games": 1, "skipped": 0, "final": 0}

    from shared.feeds import espn
    monkeypatch.setattr(sync_games, "parlay_leagues",
                        lambda: {"NBA": ["basketball_nba"],
                                 "NHL": ["icehockey_nhl"]})
    monkeypatch.setattr(sync_games, "sync_parlay_league", flaky)
    monkeypatch.setattr(espn, "SPORT_PATHS", {})

    with pytest.raises(RuntimeError, match="NBA"):
        sync_games.run(verbose=False, league="NHL") if False else \
            sync_games.run(verbose=False, league=None, back=0, days=0)
    assert synced == ["NHL"]
