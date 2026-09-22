"""Correlation measured from the archive, and the replication test that
decides how much of it may be used.

This project already paid for the lesson once: pair-SPECIFIC lifts have a
split-half r of 0.027 and using their magnitude is how you talk yourself into
a bet. The measurement here is at a coarser resolution, and the tests exist to
keep the coarseness honest -- if same_team stat-pair detail ever starts being
used without passing a replication test, one of these fails.
"""

import pytest

from batch_pickem import recommendations as ui
from shared import correlations as C
from shared import boardstore, db, identity, outcomestore

MLB = "MLB"
PITCH = "2026-09-03T23:40:00Z"


def _leg(pid, player, team, stat, hit, game="g1"):
    """One graded leg, written straight into the archive."""
    con = db.connect()
    with db.write_lock:
        # Columns named, not positional: a positional INSERT breaks the moment
        # the archive gains a field, which is a test failing for a reason that
        # has nothing to do with what it is testing.
        con.execute(
            """INSERT OR REPLACE INTO graded_legs(
                 projection_id, game_id, player_id, stat_key, league, player,
                 team, stat, line, tier, value, outcome_source, over_hit,
                 is_push, commence_time, game_date, board_seen_ts, graded_ts)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (pid, game, f"mlb:{player}", stat.lower(), MLB, player, team,
             stat, 0.5, "standard", 1.0 if hit else 0.0, "mlb_statsapi",
             1 if hit else 0, 0, PITCH, "2026-09-03", 1.0, 1.0))
        con.commit()


class TestRelationship:
    def test_same_player_beats_same_team(self):
        a = {"player_id": "p1", "player": "A", "team": "CHC"}
        b = {"player_id": "p1", "player": "A", "team": "CHC"}
        assert C.relationship(a, b) == "same_player"

    def test_teammates(self):
        assert C.relationship({"player": "A", "team": "CHC"},
                              {"player": "B", "team": "CHC"}) == "same_team"

    def test_opponents_require_the_SAME_game(self):
        """"opponent" is a same-game relationship, because that is the only
        kind that was measured: _pairs_sql joins ON b.game_id = a.game_id.

        This asserted "opponent" for any two different teams, which is how a
        same-game lift came to be applied to legs in different games. On a
        three-leg spread -- built by _pick_spread to be "uncorrelated by
        construction" -- that took the joint from 0.216 to 0.267 and the
        reported EV from +29.6% to +60.3%."""
        assert C.relationship(
            {"player": "A", "team": "CHC", "game_id": "g1"},
            {"player": "B", "team": "MIA", "game_id": "g1"}) == "opponent"

    def test_different_games_are_independent(self):
        assert C.relationship(
            {"player": "A", "team": "CHC", "game_id": "g1"},
            {"player": "B", "team": "MIA", "game_id": "g2"}) == C.INDEPENDENT

    def test_an_unknowable_game_is_independent_not_opponent(self):
        """board.game_id is populated for MLB only -- 2,086 of 54,033 rows --
        so for most leagues the question cannot be asked. The honest answer is
        independence, which is also the side of the error that does not
        inflate an entry's own EV."""
        assert C.relationship({"player": "A", "team": "CHC"},
                              {"player": "B", "team": "MIA"}) == C.INDEPENDENT

    def test_an_uncorrelated_spread_gets_no_boost(self):
        legs = [{"player": p, "player_id": p, "team": t,
                 "stat": "Hits", "tier": "standard", "prob": 0.60}
                for p, t in (("A", "T1"), ("B", "T2"), ("C", "T3"))]
        j = C.joint(legs)

        assert j["boost"] == 1.0
        assert j["pairs"] == []
        assert abs(j["joint"] - j["independent"]) < 1e-9


class TestLift:
    def test_an_unmeasured_relationship_is_independent(self):
        """Never invent correlation. Absent evidence means 1.0."""
        assert C.lift("same_team") == 1.0

    def test_a_measured_lift_is_returned(self):
        con = db.connect()
        with db.write_lock:
            con.execute("INSERT INTO correlations_by_tier VALUES"
                        "('same_team','*','*','*',9999,0.3,0.3,0.11,1.22,0)")
            con.commit()
        assert C.lift("same_team") == 1.22

    def test_a_lift_near_one_is_treated_as_independence(self):
        """1.004 is not a correction, it is false precision -- and applying it
        invites reading any deviation as signal."""
        con = db.connect()
        with db.write_lock:
            con.execute("INSERT INTO correlations_by_tier VALUES"
                        "('opponent','*','*','*',9999,0.3,0.3,0.09,1.004,0)")
            con.commit()
        assert C.lift("opponent") == 1.0


class TestStatPairResolution:
    """Detail only where it replicates."""

    def _store(self, rel, sa, sb, lift, pairs=5000, tier=C.ALL_TIERS):
        con = db.connect()
        lo, hi = sorted((sa, sb))
        with db.write_lock:
            con.execute(
                f"INSERT OR REPLACE INTO {C.TABLE}(rel, tier, stat_a, stat_b,"
                " pairs, p_a, p_b, p_both, lift, measured_ts)"
                " VALUES(?,?,?,?,?,0.3,0.3,0.1,?,0)",
                (rel, tier, lo, hi, pairs, lift))
            con.execute(
                f"INSERT OR REPLACE INTO {C.TABLE}(rel, tier, stat_a, stat_b,"
                " pairs, p_a, p_b, p_both, lift, measured_ts)"
                " VALUES(?,?,'*','*',999999,0.3,0.3,0.1,?,0)",
                (rel, tier, 1.05))
            # Stat-pair detail is now gated on THIS TIER having passed its own
            # split-half test, so these fixtures grant that licence. The
            # refusal path -- a tier that has not earned it -- is covered in
            # test_replication_licence.py.
            con.execute(
                "INSERT OR REPLACE INTO correlation_replication "
                "VALUES(?,?,0.95,50,0)", (rel, tier))
            con.commit()

    def test_same_player_uses_the_stat_pair(self):
        """r = 0.97: a player's hits and total bases are the same event
        counted twice, which is why it replicates."""
        self._store("same_player", "Home Runs", "RBIs", 3.5)
        assert C.lift_for("same_player", "Home Runs", "RBIs") == 3.5

    def test_the_lookup_is_order_free(self):
        self._store("same_player", "Home Runs", "RBIs", 3.5)
        assert C.lift_for("same_player", "RBIs", "Home Runs") == 3.5

    def test_same_team_ignores_stat_pair_detail(self):
        """r = 0.22. 'Hits x Runs = 1.22' looks like structure and does not
        survive to the next three slates."""
        self._store("same_team", "Hits", "Runs", 1.44)
        assert C.lift_for("same_team", "Hits", "Runs") == 1.05

    def test_a_thin_stat_pair_falls_back(self):
        self._store("same_player", "Hits", "Walks", 9.0, pairs=3)
        assert C.lift_for("same_player", "Hits", "Walks") == 1.05

    def test_same_team_is_not_in_the_replicating_set(self):
        assert "same_team" not in C.REPLICATES
        assert "same_player" in C.REPLICATES


class TestJoint:
    def _lift(self, rel, value, tier=C.ALL_TIERS):
        con = db.connect()
        with db.write_lock:
            con.execute(
                f"INSERT OR REPLACE INTO {C.TABLE}(rel, tier, stat_a, stat_b,"
                " pairs, p_a, p_b, p_both, lift, measured_ts)"
                " VALUES(?,?,'*','*',999999,0.3,0.3,0.1,?,0)",
                (rel, tier, value))
            con.commit()

    def test_independent_legs_multiply(self):
        legs = [{"player": "A", "team": "CHC", "prob": 0.5},
                {"player": "B", "team": "MIA", "prob": 0.5}]
        assert C.joint(legs)["joint"] == pytest.approx(0.25)

    def test_correlated_legs_raise_the_joint(self):
        """Every leg must hit, so positive correlation HELPS an all-must-hit
        entry: teammates clear together when the team scores."""
        self._lift("same_team", 1.2)
        legs = [{"player": "A", "team": "CHC", "prob": 0.5},
                {"player": "B", "team": "CHC", "prob": 0.5}]
        j = C.joint(legs)
        assert j["independent"] == pytest.approx(0.25)
        assert j["joint"] == pytest.approx(0.30)

    def test_the_boost_is_capped(self):
        """A pairwise product overstates the true multi-way joint, and the
        error grows with entry size. A builder that overstates its own joint is
        talking itself into a bet."""
        self._lift("same_team", 3.0)
        legs = [{"player": c, "team": "CHC", "prob": 0.6} for c in "ABC"]
        assert C.joint(legs)["boost"] == C.MAX_LIFT_BOOST

    def test_it_never_exceeds_certainty(self):
        self._lift("same_team", 3.0)
        legs = [{"player": "A", "team": "CHC", "prob": 0.95},
                {"player": "B", "team": "CHC", "prob": 0.95}]
        assert C.joint(legs)["joint"] <= 1.0

    def test_correlated_pairs_are_named(self):
        self._lift("same_team", 1.2)
        legs = [{"player": "A", "team": "CHC", "prob": 0.5},
                {"player": "B", "team": "CHC", "prob": 0.5}]
        pairs = C.joint(legs)["pairs"]
        assert len(pairs) == 1 and pairs[0]["rel"] == "same_team"

    def test_a_single_leg_has_no_pairs(self):
        assert C.joint([{"player": "A", "prob": 0.5}])["pairs"] == []


class TestSplitHalf:
    def test_it_reports_per_relationship(self):
        """The pooled number is a trap: same_player pairs sit near 1.5 in both
        halves and opponent pairs near 1.0, so the ordering correlates
        beautifully while saying nothing about any individual pair."""
        out = C.split_half_r()
        assert "by_rel" in out or "why" in out

    def test_too_few_dates_refuses(self):
        _leg("1", "A", "CHC", "Hits", True)
        out = C.split_half_r()
        assert out.get("r", None) is None


class TestSlipShapes:
    """The recommendation engine offering both, with the trade visible."""

    def _legs(self):
        return [
            {"player": "A", "team": "NYM", "league": MLB, "prob": 0.60,
             "stat": "Hits", "line": 0.5, "side": "over", "edge": 0.05},
            {"player": "B", "team": "NYM", "league": MLB, "prob": 0.59,
             "stat": "Hits", "line": 0.5, "side": "over", "edge": 0.04},
            {"player": "C", "team": "CHC", "league": MLB, "prob": 0.58,
             "stat": "Hits", "line": 0.5, "side": "over", "edge": 0.03},
            {"player": "D", "team": "MIA", "league": MLB, "prob": 0.57,
             "stat": "Hits", "line": 0.5, "side": "over", "edge": 0.02},
        ]

    def test_spread_takes_one_leg_per_team(self):
        picked = ui._pick_spread(self._legs(), 3)
        assert len({l["team"] for l in picked}) == 3

    def test_stacked_takes_two_from_one_team(self):
        """Plus one from another, because PrizePicks requires two teams -- a
        pure stack is not placeable."""
        picked = ui._pick_stacked(self._legs(), 3)
        teams = [l["team"] for l in picked]
        assert teams.count("NYM") == 2
        assert len(set(teams)) == 2

    def test_both_shapes_are_offered(self):
        shapes = {s["shape"] for s in ui._best_slips(self._legs(), sizes=(3,))}
        assert shapes == {"spread", "stacked"}

    def test_stacking_raises_ev_when_correlation_is_measured(self):
        con = db.connect()
        with db.write_lock:
            # Stored for the STANDARD tier: `_best_slips` builds standard-tier
            # legs, and joint() now looks up the lift for the pair's own tier
            # rather than the pooled row.
            con.execute(
                f"INSERT OR REPLACE INTO {C.TABLE}(rel, tier, stat_a, stat_b,"
                " pairs, p_a, p_b, p_both, lift, measured_ts)"
                " VALUES('same_team','standard','*','*',999999,"
                "0.3,0.3,0.1,1.2,0)")
            con.commit()
        slips = {s["shape"]: s for s in
                 ui._best_slips(self._legs(), sizes=(3,))}
        assert slips["stacked"]["ev"] > slips["stacked"]["ev_independent"]
        assert slips["stacked"]["boost"] > 1.0
        assert slips["spread"]["boost"] == 1.0

    def test_the_independent_ev_is_kept_alongside(self):
        """So the reader can see what correlation is worth, rather than being
        handed one number and asked to trust it."""
        for s in ui._best_slips(self._legs(), sizes=(3,)):
            assert "ev_independent" in s and "ev" in s

    def test_results_are_ranked_best_first(self):
        evs = [s["ev"] for s in ui._best_slips(self._legs(), sizes=(2, 3))]
        assert evs == sorted(evs, reverse=True)


# Moved from tests/test_api_smoke.py when the Python UI was retired.

def test_a_stack_never_doubles_up_on_one_player():
    """`stacked` must mean distinct players on one team.

    The board carries several stats per hitter, so taking the first n-1 rows
    of a team could return two legs on one player. That is a same_player pair,
    and standard tier has no licence to price stat-pair detail -- so it is a
    shape the engine cannot value and therefore should not offer.
    """
    clears = [
        {"player": "A", "player_id": "p1", "team": "NYY", "league": "MLB",
         "stat": "Hits", "prob": 0.55, "tier": "standard"},
        {"player": "A", "player_id": "p1", "team": "NYY", "league": "MLB",
         "stat": "Total Bases", "prob": 0.54, "tier": "standard"},
        {"player": "B", "player_id": "p2", "team": "NYY", "league": "MLB",
         "stat": "Runs", "prob": 0.53, "tier": "standard"},
        {"player": "C", "player_id": "p3", "team": "BOS", "league": "MLB",
         "stat": "Hits", "prob": 0.52, "tier": "standard"},
    ]
    legs = ui._pick_stacked(clears, 3)
    ids = [x["player_id"] for x in legs]
    assert len(ids) == len(set(ids)), f"same player twice: {ids}"
    assert len(legs) == 3
    assert {x["team"] for x in legs} == {"NYY", "BOS"}


def test_a_team_without_enough_distinct_players_cannot_fill_a_stack():
    """Six legs across two players is not a four-stack."""
    clears = [
        {"player": "A", "player_id": "p1", "team": "NYY", "league": "MLB",
         "stat": s, "prob": 0.55, "tier": "standard"}
        for s in ("Hits", "Total Bases", "Runs")
    ] + [
        {"player": "B", "player_id": "p2", "team": "NYY", "league": "MLB",
         "stat": s, "prob": 0.54, "tier": "standard"}
        for s in ("Hits", "Runs")
    ] + [
        {"player": "C", "player_id": "p3", "team": "BOS", "league": "MLB",
         "stat": "Hits", "prob": 0.52, "tier": "standard"},
    ]
    assert ui._pick_stacked(clears, 4) == []      # needs 3 distinct on a team
    assert len(ui._pick_stacked(clears, 3)) == 3  # 2 distinct + 1 elsewhere
