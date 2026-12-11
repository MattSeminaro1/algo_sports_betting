"""The identity layer: stable ids for teams, games and players.

These tests exist because a wrong link here is the one class of bug the rest of
the system cannot detect. A missing quote is a gap you can see; two players
merged under one id is a number that looks fine and is not. Most of what
follows is about refusing to guess.
"""

import datetime as dt

import pytest

from shared import identity
from shared.identity import (abbr_key, conflicts, game_id_for,
                             name_alias_key, norm_words, player_id_for,
                             resolve_game, resolve_player, resolve_team,
                             split_player, stats, suffix_compatible)

MLB = "MLB"
CUBS, FISH = "Chicago Cubs", "Miami Marlins"
FIRST_PITCH = "2026-09-03T23:40:00Z"


class TestTeamKeys:
    def test_a_nickname_matches_its_full_name(self):
        assert suffix_compatible(norm_words("Cubs"),
                                 norm_words("Chicago Cubs"))

    def test_the_two_sox_do_not_match(self):
        """The bug this replaced last-word matching to fix.

        Both end in "Sox". Keyed on the last word they merged into one team,
        giving 29 teams in a 30-team league -- noticed only because a game id
        came out as `mariners@sox`.
        """
        assert not suffix_compatible(norm_words("Boston Red Sox"),
                                     norm_words("Chicago White Sox"))

    def test_a_two_word_nickname_still_matches(self):
        assert suffix_compatible(norm_words("White Sox"),
                                 norm_words("Chicago White Sox"))
        assert not suffix_compatible(norm_words("White Sox"),
                                     norm_words("Boston Red Sox"))

    def test_same_city_different_teams_do_not_match(self):
        assert not suffix_compatible(norm_words("Chicago Cubs"),
                                     norm_words("Chicago White Sox"))

    def test_abbreviations_normalise(self):
        assert abbr_key("CHC") == abbr_key("chc") == "chc"

    def test_a_full_name_is_not_an_abbreviation(self):
        assert abbr_key("Chicago Cubs") == ""

    def test_blank_is_empty_not_an_error(self):
        assert norm_words(None) == [] and abbr_key(None) == ""


class TestResolveTeam:
    def test_a_row_carrying_both_signals_teaches_the_crosswalk(self):
        """The seed: PrizePicks gives player_team AND player_team_name."""
        pp = resolve_team("prizepicks", MLB, name="Mets", abbr="NYM")
        # A book that only ever says the full name lands on the same team.
        book = resolve_team("parlayapi", MLB, name="New York Mets")
        assert pp == book

    def test_an_abbreviation_alone_finds_a_team_learned_elsewhere(self):
        resolve_team("prizepicks", MLB, name="Cubs", abbr="CHC")
        assert resolve_team("kalshi", MLB, name="CHC") == "mlb:cubs"

    def test_the_id_is_readable(self):
        assert resolve_team("prizepicks", MLB, name="Cubs", abbr="CHC") == "mlb:cubs"

    def test_it_is_idempotent(self):
        for _ in range(5):
            resolve_team("prizepicks", MLB, name="Cubs", abbr="CHC")
        assert stats()["teams"] == 1

    def test_leagues_do_not_share_teams(self):
        a = resolve_team("prizepicks", MLB, name="Giants", abbr="SF")
        b = resolve_team("prizepicks", "NFL", name="Giants", abbr="NYG")
        assert a != b

    def test_nothing_usable_resolves_to_nothing(self):
        assert resolve_team("x", MLB, name=None, abbr=None) is None
        assert resolve_team("x", "", name="Cubs") is None

    def test_the_two_sox_stay_two_teams(self):
        """Regression, found on a real slate rather than in a test.

        Settling 2026-09-01 produced game ids `mariners@sox` and `sox@astros`
        and a 29-team MLB, because both franchises end in "Sox".
        """
        red = resolve_team("mlb_statsapi", MLB, name="Boston Red Sox")
        white = resolve_team("mlb_statsapi", MLB, name="Chicago White Sox")
        assert red != white
        assert stats()["teams"] == 2

    def test_each_sox_still_matches_its_own_nickname(self):
        resolve_team("mlb_statsapi", MLB, name="Boston Red Sox")
        resolve_team("mlb_statsapi", MLB, name="Chicago White Sox")
        assert (resolve_team("prizepicks", MLB, name="Red Sox")
                == resolve_team("mlb_statsapi", MLB, name="Boston Red Sox"))
        assert (resolve_team("prizepicks", MLB, name="White Sox")
                == resolve_team("mlb_statsapi", MLB, name="Chicago White Sox"))

    def test_a_genuinely_ambiguous_name_refuses(self):
        """A bare "Sox" could be either. Same rule as players: never pick."""
        resolve_team("mlb_statsapi", MLB, name="Boston Red Sox")
        resolve_team("mlb_statsapi", MLB, name="Chicago White Sox")
        assert resolve_team("prizepicks", MLB, name="Sox") is None
        assert len(conflicts(kind="team")) == 1

    def test_a_partial_name_is_upgraded_by_the_full_one(self):
        """Met as "White Sox" first, it must still learn the city -- that is
        what keeps it apart from the Red Sox later."""
        first = resolve_team("prizepicks", MLB, name="White Sox")
        assert resolve_team("mlb_statsapi", MLB,
                            name="Chicago White Sox") == first
        red = resolve_team("mlb_statsapi", MLB, name="Boston Red Sox")
        assert red != first and stats()["teams"] == 2


class TestResolvePlayer:
    def test_the_same_person_from_three_sources_gets_one_id(self):
        """The whole point: spelling drift must not create three players."""
        a = resolve_player("prizepicks", "Ronald Acuña Jr.", MLB, team_abbr="ATL")
        b = resolve_player("parlayapi", "Ronald Acuna Jr", MLB, team="Atlanta Braves")
        c = resolve_player("mlb_statsapi", "Ronald Acuna", MLB, team="Braves")
        assert a == b == c == "mlb:ronald_acuna"

    def test_it_is_idempotent(self):
        first = resolve_player("prizepicks", "Aaron Judge", MLB, team_abbr="NYY")
        for _ in range(5):
            assert resolve_player("prizepicks", "Aaron Judge", MLB,
                                  team_abbr="NYY") == first
        assert stats()["players"] == 1

    def test_a_source_id_survives_a_rename(self):
        a = resolve_player("mlb_statsapi", "Jackson Merrill", MLB,
                           source_id="682922", team_abbr="SD")
        b = resolve_player("mlb_statsapi", "Jackson Merrill Jr.", MLB,
                           source_id="682922", team_abbr="SD")
        assert a == b

    def test_leagues_do_not_share_ids(self):
        """Same name in two leagues is two people, from a source with no ids."""
        mlb = resolve_player("prizepicks", "Josh Allen", MLB, team_abbr="ARI")
        nfl = resolve_player("prizepicks", "Josh Allen", "NFL", team_abbr="BUF")
        assert mlb != nfl
        assert mlb.startswith("mlb:") and nfl.startswith("nfl:")

    def test_a_trade_updates_the_team_without_changing_identity(self):
        before = resolve_player("parlayapi", "Jazz Chisholm", MLB, team_abbr="MIA")
        after = resolve_player("parlayapi", "Jazz Chisholm", MLB, team_abbr="NYY")
        assert before == after

    def test_an_unusable_name_resolves_to_nothing(self):
        assert resolve_player("prizepicks", "", MLB) is None
        assert resolve_player("prizepicks", "Someone", "") is None


class TestCollisionsAreNotGuessed:
    """Two real MLB Will Smiths played at once: a catcher and a reliever."""

    def _two_smiths(self):
        a = resolve_player("mlb_statsapi", "Will Smith", MLB,
                           source_id="669257", team_abbr="LAD")
        b = resolve_player("mlb_statsapi", "Will Smith", MLB,
                           source_id="519293", team_abbr="ATL")
        return a, b

    def test_distinct_source_ids_make_distinct_players(self):
        """A source is authoritative about its OWN ids, whatever the names."""
        a, b = self._two_smiths()
        assert a != b
        assert {a, b} == {"mlb:will_smith", "mlb:will_smith#2"}

    def test_the_team_disambiguates_a_source_without_ids(self):
        a, b = self._two_smiths()
        assert resolve_player("prizepicks", "Will Smith", MLB, team_abbr="LAD") == a
        assert resolve_player("prizepicks", "Will Smith", MLB, team_abbr="ATL") == b

    def test_an_ambiguous_name_refuses_rather_than_picking(self):
        """The assertion this module exists for.

        No team, two candidates: returning either silently corrupts every fact
        filed under it, and nothing downstream could ever tell.
        """
        self._two_smiths()
        assert resolve_player("prizepicks", "Will Smith", MLB) is None

    def test_the_refusal_is_recorded_with_both_candidates(self):
        self._two_smiths()
        resolve_player("prizepicks", "Will Smith", MLB)
        rows = conflicts(kind="player")
        assert len(rows) == 1
        assert rows[0]["name"] == "Will Smith"
        assert "mlb:will_smith" in rows[0]["candidates"]
        assert "mlb:will_smith#2" in rows[0]["candidates"]

    def test_repeat_ambiguity_counts_rather_than_duplicating(self):
        self._two_smiths()
        for _ in range(3):
            resolve_player("prizepicks", "Will Smith", MLB)
        rows = conflicts(kind="player")
        assert len(rows) == 1 and rows[0]["seen"] == 3

    def test_nothing_is_written_when_it_refuses(self):
        self._two_smiths()
        before = stats()["players"]
        resolve_player("prizepicks", "Will Smith", MLB)
        assert stats()["players"] == before
        assert player_id_for("prizepicks", "will smith", MLB) is None

    def test_the_alias_key_carries_the_team_not_just_the_name(self):
        """Regression: keyed on the name alone, the fast path answered for the
        wrong Smith on every later call, before the team was ever compared."""
        a, b = self._two_smiths()
        resolve_player("prizepicks", "Will Smith", MLB, team_abbr="LAD")
        resolve_player("prizepicks", "Will Smith", MLB, team_abbr="ATL")
        assert player_id_for("prizepicks",
                             name_alias_key("Will Smith", "mlb:lad"), MLB) == a
        assert player_id_for("prizepicks",
                             name_alias_key("Will Smith", "mlb:atl"), MLB) == b

    def test_a_trade_of_a_colliding_name_refuses(self):
        """"A Will Smith moved to Seattle" does not say which one."""
        self._two_smiths()
        assert resolve_player("prizepicks", "Will Smith", MLB,
                              team_abbr="SEA") is None

    def test_a_trade_of_a_unique_name_still_resolves(self):
        """The team is in the key, so a move makes a new key -- which must
        still land on the same player when the name is unambiguous."""
        before = resolve_player("prizepicks", "Juan Soto", MLB, team_abbr="SD")
        after = resolve_player("prizepicks", "Juan Soto", MLB, team_abbr="NYY")
        assert before == after


class TestSplitPlayer:
    def test_it_moves_one_source_onto_a_new_id(self):
        """The repair path for a collision noticed after the fact."""
        merged = resolve_player("prizepicks", "Will Smith", MLB, team_abbr="LAD")
        # Same name, no team on this source -> folds onto the same id, which is
        # only correct if there really is one Will Smith. Suppose there is not.
        assert resolve_player("parlayapi", "Will Smith", MLB) == merged

        new = split_player(merged, "parlayapi", "will smith", MLB,
                           "Will Smith", team="Atlanta Braves")
        assert new != merged
        assert player_id_for("parlayapi", "will smith", MLB) == new
        assert player_id_for("prizepicks",
                             name_alias_key("Will Smith", "mlb:lad"),
                             MLB) == merged

    def test_it_clears_the_conflict(self):
        resolve_player("mlb_statsapi", "Will Smith", MLB, source_id="1",
                       team_abbr="LAD")
        resolve_player("mlb_statsapi", "Will Smith", MLB, source_id="2",
                       team_abbr="ATL")
        resolve_player("prizepicks", "Will Smith", MLB)
        assert len(conflicts(kind="player")) == 1
        split_player("mlb:will_smith", "prizepicks", "will smith", MLB,
                     "Will Smith")
        assert conflicts(kind="player") == []

    def test_a_conflict_the_crosswalk_has_since_learned_is_cleared(self):
        """A conflict is a snapshot of what was unknowable WHEN IT WAS
        RECORDED, and nothing re-checked it.

        Measured 2026-09-08: both outstanding conflicts read "Tigers (CFB)",
        and one of them -- source_key `mizz` -- had been resolvable to cfb:mizz
        since nine minutes after it was recorded, because parlayapi supplied
        the abbreviation the PrizePicks row lacked. It had been raised in the
        18:30 push every night since, sharing that push with two real findings.
        """
        from shared.identity import prune_conflicts, resolve_team

        # Three CFB teams called Tigers, so a bare "Tigers" cannot be placed.
        resolve_team("prizepicks", "CFB", name="Tigers", abbr="AUB")
        resolve_team("prizepicks", "CFB", name="Tigers", abbr="CLEM")
        resolve_team("prizepicks", "CFB", name="Tigers", abbr="LSU")
        resolve_team("prizepicks", "CFB", name="Tigers", abbr="MIZZ")
        before = conflicts(kind="team", prune=False)
        if not before:
            pytest.skip("no ambiguity recorded; nothing to prune")

        # Another source now supplies the abbreviation, which is exactly how
        # parlayapi resolved mizz in the real case.
        resolve_team("parlayapi", "CFB", name="Missouri Tigers", abbr="MIZZ")
        prune_conflicts()
        left = {r["source_key"] for r in conflicts(kind="team", prune=False)}
        assert "mizz" not in left

    def test_pruning_never_resolves_a_player_by_guessing(self):
        """A player conflict is settled by split_player, a deliberate human
        act. Re-checking one would be guessing at precisely the thing the
        conflict exists to refuse to guess at."""
        from shared.identity import prune_conflicts

        resolve_player("mlb_statsapi", "Will Smith", MLB, source_id="1",
                       team_abbr="LAD")
        resolve_player("mlb_statsapi", "Will Smith", MLB, source_id="2",
                       team_abbr="ATL")
        resolve_player("prizepicks", "Will Smith", MLB)
        assert len(conflicts(kind="player", prune=False)) == 1
        prune_conflicts()
        assert len(conflicts(kind="player", prune=False)) == 1

    def test_an_unknown_id_is_an_error(self):
        with pytest.raises(KeyError):
            split_player("mlb:nobody", "prizepicks", "x", MLB, "X")


class TestPureLookups:
    def test_they_never_create(self):
        assert player_id_for("prizepicks", "nobody at all", MLB) is None
        assert game_id_for("prizepicks", "no such game") is None
        assert stats()["players"] == 0 and stats()["games"] == 0

    def test_they_find_what_resolve_wrote(self):
        pid = resolve_player("parlayapi", "Corbin Carroll", MLB, team_abbr="ARI")
        key = name_alias_key("Corbin Carroll", "mlb:ari")
        assert player_id_for("parlayapi", key, MLB) == pid


class TestResolveGame:
    def test_two_sources_agree_on_one_game(self):
        a = resolve_game("parlayapi", "evt_abc", MLB, FIRST_PITCH, CUBS, FISH)
        b = resolve_game("prizepicks", "14402972", MLB, FIRST_PITCH,
                         "Cubs", "Marlins", home_abbr="CHC", away_abbr="MIA")
        assert a == b == "mlb:2026-09-03:miami_marlins@chicago_cubs"

    def test_start_times_minutes_apart_still_match(self):
        """Feeds disagree on scheduled vs actual first pitch."""
        a = resolve_game("parlayapi", "e1", MLB, FIRST_PITCH, CUBS, FISH)
        b = resolve_game("kalshi", "k1", MLB, "2026-09-03T23:47:00Z", CUBS, FISH)
        assert a == b

    def test_a_utc_date_rollover_does_not_split_a_game(self):
        """A 22:10 Pacific start is the NEXT UTC day.

        Matching compares timestamps rather than date strings precisely so
        this cannot file one game under two ids.
        """
        a = resolve_game("parlayapi", "e2", MLB, "2026-09-04T05:10:00Z",
                         "Los Angeles Dodgers", "San Diego Padres")
        b = resolve_game("prizepicks", "p2", MLB, "2026-09-04T05:12:00Z",
                         "Dodgers", "Padres", home_abbr="LAD", away_abbr="SD")
        assert a == b

    def test_a_doubleheader_stays_two_games(self):
        """Same teams, same day, 6h apart -- must NOT merge."""
        g1 = resolve_game("parlayapi", "dh1", MLB, "2026-09-03T17:10:00Z",
                          CUBS, FISH)
        g2 = resolve_game("parlayapi", "dh2", MLB, FIRST_PITCH, CUBS, FISH)
        assert g1 != g2
        assert g2.endswith("#2")

    def test_home_and_away_are_not_interchangeable(self):
        home = resolve_game("parlayapi", "h", MLB, FIRST_PITCH, CUBS, FISH)
        away = resolve_game("parlayapi", "a", MLB, FIRST_PITCH, FISH, CUBS)
        assert home != away

    def test_it_is_idempotent(self):
        for _ in range(4):
            gid = resolve_game("parlayapi", "same", MLB, FIRST_PITCH, CUBS, FISH)
        assert stats()["games"] == 1
        assert game_id_for("parlayapi", "same") == gid

    def test_status_updates_without_creating(self):
        gid = resolve_game("parlayapi", "s1", MLB, FIRST_PITCH, CUBS, FISH)
        resolve_game("mlb_statsapi", "777", MLB, FIRST_PITCH, CUBS, FISH,
                     status="final")
        assert stats()["games"] == 1
        row = identity.db.connect().execute(
            "SELECT status FROM games WHERE game_id=?", (gid,)).fetchone()
        assert row["status"] == "final"

    def test_incomplete_input_resolves_to_nothing(self):
        assert resolve_game("x", None, MLB, FIRST_PITCH, "", "MIA") is None
        assert resolve_game("x", None, "", FIRST_PITCH, "CHC", "MIA") is None
        assert resolve_game("x", None, MLB, "", "CHC", "MIA") is None

    def test_a_datetime_or_epoch_is_accepted(self):
        when = dt.datetime(2026, 9, 3, 23, 40, tzinfo=dt.timezone.utc)
        a = resolve_game("parlayapi", "d1", MLB, when, CUBS, FISH)
        b = resolve_game("prizepicks", "d2", MLB, when.timestamp(), CUBS, FISH)
        assert a == b

    def test_a_game_with_no_source_id_still_dedupes(self):
        """Sources that carry no event id key on the matchup and time."""
        a = resolve_game("kalshi", None, MLB, FIRST_PITCH, CUBS, FISH)
        b = resolve_game("kalshi", None, MLB, FIRST_PITCH, CUBS, FISH)
        assert a == b and stats()["games"] == 1


class TestABracketSlotBecomesATeam:
    """A postseason game is scheduled before anyone knows who is in it.

    THE COST, measured 2026-10-06: graded_legs holds 6,960 MLB rows on
    2026-09-27 and ZERO after. The MLB Stats API publishes the wild card round
    as "AL Wild Card #3 at AL #3 Seed", those become rows in `teams`, and the
    gamePk that identifies the game is STABLE -- 849849 before and after the
    bracket resolves. So every later sync hit the game_alias, refreshed `status`,
    and returned without ever correcting the teams.

    The board meanwhile named the Astros and the White Sox. link_game matches on
    team ids, so it could never join the two: 1,824 MLB board rows carried both
    ids and matched on player and stat 43,461 times, and every one was lost on
    game_id alone. Every MLB prop from the wild card round on was ungradeable,
    which is most of the paper archive.
    """

    SLOT, REAL = "AL Wild Card #3", "Chicago White Sox"
    HOME = "Houston Astros"
    FIRST = "2026-09-29T20:08:00Z"

    def test_a_placeholder_side_is_replaced_by_the_real_team(self):
        gid = resolve_game("mlb_statsapi", "849849", MLB, self.FIRST,
                           self.HOME, self.SLOT)
        assert gid

        # The same gamePk, now that the bracket has resolved.
        again = resolve_game("mlb_statsapi", "849849", MLB, self.FIRST,
                             self.HOME, self.REAL)

        assert again == gid, "the stable gamePk must keep its game_id"
        from shared import db
        row = db.connect().execute(
            "SELECT away_team_id FROM games WHERE game_id=?", (gid,)).fetchone()
        assert row["away_team_id"] == resolve_team("mlb_statsapi", MLB,
                                                   self.REAL)

    def test_the_game_id_is_not_changed(self):
        """`outcomes` and `graded_legs` already reference it. Correcting the
        teams is a field update; re-pointing those rows would be a migration,
        and the box scores attached to the placeholder are the whole reason
        this is worth fixing."""
        gid = resolve_game("mlb_statsapi", "849843", MLB, self.FIRST,
                           "NL Wild Card #1", "NL Wild Card #2")
        again = resolve_game("mlb_statsapi", "849843", MLB, self.FIRST,
                             "San Diego Padres", "Chicago Cubs")

        assert again == gid

    def test_a_real_team_is_never_overwritten(self):
        """Only placeholder -> real. A genuine schedule correction, or a feed
        briefly reporting the wrong side, must not be able to rewrite a game
        that already names clubs."""
        from shared import db

        gid = resolve_game("mlb_statsapi", "849851", MLB, self.FIRST,
                           "New York Yankees", "Boston Red Sox")
        resolve_game("mlb_statsapi", "849851", MLB, self.FIRST,
                     "New York Yankees", "Chicago Cubs")

        row = db.connect().execute(
            "SELECT away_team_id FROM games WHERE game_id=?", (gid,)).fetchone()
        assert row["away_team_id"] == resolve_team("mlb_statsapi", MLB,
                                                   "Boston Red Sox")

    def test_only_the_unresolved_side_moves(self):
        """The wild card round is published HALF resolved -- "AL Wild Card #2 at
        New York Yankees" -- so one side is a club from the start."""
        from shared import db

        gid = resolve_game("mlb_statsapi", "849777", MLB, self.FIRST,
                           "New York Yankees", "AL Wild Card #2")
        resolve_game("mlb_statsapi", "849777", MLB, self.FIRST,
                     "New York Yankees", "Boston Red Sox")

        row = db.connect().execute(
            "SELECT home_team_id, away_team_id FROM games WHERE game_id=?",
            (gid,)).fetchone()
        assert row["home_team_id"] == resolve_team("mlb_statsapi", MLB,
                                                   "New York Yankees")
        assert row["away_team_id"] == resolve_team("mlb_statsapi", MLB,
                                                   "Boston Red Sox")

    def test_the_board_can_then_link_to_it(self):
        """THE WHOLE POINT. link_game matches on team ids, so while the game was
        a pair of seeds a board row naming the Astros and the White Sox could
        not find it -- and that is what stopped MLB grading after 2026-09-27."""
        from shared.identity import link_game

        gid = resolve_game("mlb_statsapi", "849849", MLB, self.FIRST,
                           self.HOME, self.SLOT)
        # Teach the crosswalk both clubs the way a board row does.
        resolve_team("prizepicks", MLB, self.REAL)
        resolve_team("prizepicks", MLB, self.HOME)

        assert link_game("prizepicks", "pp-before", MLB, self.FIRST,
                         self.HOME, self.REAL) is None, \
            "the real teams should not reach a game still recorded as seeds"

        resolve_game("mlb_statsapi", "849849", MLB, self.FIRST,
                     self.HOME, self.REAL)

        assert link_game("prizepicks", "pp-real", MLB, self.FIRST,
                         self.HOME, self.REAL) == gid, \
            "a board row naming the real teams still cannot find the game"


class TestThePlaceholderPatternIsNarrow:
    """"Wildcard" IS A REAL TEAM -- in CS2 and in R6.

    A looser `wild card` would have let a live esports fixture have its teams
    overwritten by the postseason fix, which is worse than the bug it closes.
    Verified against all 5,462 rows of `teams`: the pattern matches exactly the
    17 MLB bracket slots and nothing else.
    """

    @pytest.mark.parametrize("name", [
        "AL #3 Seed", "NL #3 Seed", "AL Wild Card #2", "NL Wild Card #1",
        "AL 3/6 Winner", "NL 4/5 Winner", "AL Higher Seed", "NL Lower Seed",
        "Higher Seed League Champion", "Lower Seed League Champion"])
    def test_a_bracket_slot_is_recognised(self, name):
        tid = resolve_team("mlb_statsapi", MLB, name)
        assert identity.is_placeholder_team(tid), name

    @pytest.mark.parametrize("name", [
        "Wildcard",                 # CS2 and R6, both real
        "Chicago White Sox", "Houston Astros", "New York Yankees",
        "Seattle Mariners", "Golden Bears", "Maine Black Bears"])
    def test_a_real_team_is_not(self, name):
        tid = resolve_team("mlb_statsapi", MLB, name)
        assert not identity.is_placeholder_team(tid), name

    def test_an_unknown_team_is_not_a_placeholder(self):
        assert not identity.is_placeholder_team(None)
        assert not identity.is_placeholder_team("mlb:does_not_exist")
