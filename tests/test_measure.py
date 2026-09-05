"""The graded-archive report, and the backfill that fills it.

The report's job is to be believed, so the tests are about not overclaiming:
a rate with no sample behind it must not be flagged, the null used for each
tier must be the right one, and the EV table must not quietly depend on the
constant it exists to check.
"""

import datetime

import pytest

from batch_pickem.payouts import IMPLIED_GOBLIN_PROB
from run import backfill, measure
from shared import boardstore, identity, outcomestore

MLB = "MLB"
FIRST_PITCH = "2026-09-03T23:40:00Z"


def _body(out: str) -> str:
    """The report's findings, without the legend that explains the markers.

    The legend quotes '<<<' to describe it, so asserting on the whole report
    would pass whether or not anything was actually flagged.
    """
    return out.split("== READING THIS ==")[0]


def _wire(n_over: int, n_under: int, tier: str = "standard",
          stat: str = "Hits", line: float = 1.5):
    """n_over legs that hit and n_under that missed, all pre-game."""
    gid = identity.resolve_game("mlb_statsapi", "1", MLB, FIRST_PITCH,
                                "Chicago Cubs", "Miami Marlins")
    # Every synthetic player below is a Cub, so nothing here would ever teach
    # the crosswalk that "MIA" is the Marlins -- and the opponent reaches the
    # linker only as that abbreviation. A real board teaches it for free,
    # because it also carries Marlins players; this stands in for them.
    identity.resolve_team("prizepicks", MLB, name="Marlins", abbr="MIA")
    rows, i = [], 0
    for hit in ([True] * n_over) + ([False] * n_under):
        i += 1
        name = f"Player {i}"
        rows.append({"projection_id": str(i), "player_display_name": name,
                     "player_team": "CHC", "player_team_name": "Cubs",
                     "league": MLB, "stat_type": stat, "line_score": line,
                     "tier": tier, "start_time": FIRST_PITCH,
                     "description": "MIA", "game_id": "g1"})
    boardstore.upsert(rows, source="scrape", observed_ts=1.0)
    for j, hit in enumerate(([True] * n_over) + ([False] * n_under), start=1):
        r = boardstore.row_for(f"Player {j}", stat)
        outcomestore.record(gid, r["player_id"], stat.lower(),
                            line + (1 if hit else -1), "mlb_statsapi")
    outcomestore.materialize_graded()
    return gid


class TestZ:
    def test_a_fair_sample_scores_near_zero(self):
        assert abs(measure._z(500, 1000, 0.50)) < 0.1

    def test_the_same_deviation_scales_with_sample(self):
        """6% off on 100 legs is noise; on 10,000 it is a finding. A report
        that cannot tell those apart is worse than no report."""
        small = measure._z(56, 100, 0.50)
        large = measure._z(5600, 10000, 0.50)
        assert abs(small) < 2 < abs(large)

    def test_direction_is_signed(self):
        assert measure._z(600, 1000, 0.50) > 0
        assert measure._z(400, 1000, 0.50) < 0

    def test_degenerate_input_is_zero_not_an_error(self):
        assert measure._z(0, 0, 0.5) == 0.0
        assert measure._z(5, 10, 0.0) == 0.0
        assert measure._z(5, 10, 1.0) == 0.0


class TestNulls:
    def test_standard_is_a_coin_flip(self):
        assert measure.NULLS["standard"] == 0.50

    def test_goblin_uses_the_payout_implied_rate(self):
        assert measure.NULLS["goblin"] == IMPLIED_GOBLIN_PROB

    def test_demon_has_no_null(self):
        """Its multiplier varies per projection and is not in the feed, so any
        constant here would invent a number that reads like a measurement."""
        assert "demon" not in measure.NULLS


class TestReport:
    def test_an_empty_archive_says_what_to_run(self):
        out = measure.report()
        assert "No graded legs" in out
        assert "run.backfill" in out

    def test_it_reports_the_measured_rate(self):
        _wire(n_over=60, n_under=40)
        out = measure.report(min_n=50)
        assert "60.0% over" in out
        assert "n=   100" in out

    def test_a_deviation_with_sample_is_flagged(self):
        _wire(n_over=300, n_under=100)   # 75% over, far from 50%
        assert "<<<" in _body(measure.report(min_n=100))

    def test_a_deviation_without_sample_is_not_flagged(self):
        """The whole point of min_n: 3-for-4 is not a finding."""
        _wire(n_over=3, n_under=1)
        assert "<<<" not in _body(measure.report(min_n=100))

    def test_the_ev_table_uses_measured_rates_not_the_constant(self):
        """The inversion has to survive IMPLIED_GOBLIN_PROB being wrong --
        that constant is derived, not observed, and checking it is the point.
        """
        _wire(n_over=50, n_under=50)                       # standard at 50%
        out = measure.report(min_n=10)
        assert "WHAT THESE RATES ARE WORTH" in out
        # 2-pick standard at exactly 50%: joint .25, breakeven 4.00x
        assert "4.00x" in out

    def test_it_names_the_independence_assumption(self):
        _wire(n_over=50, n_under=50)
        assert "independent legs" in measure.report(min_n=10)


class TestSnapshotTime:
    def test_the_filename_stamp_wins(self, tmp_path):
        """mtime is rewritten by copying or restoring a file; the stamp is
        written at capture. A wrong capture time silently changes which rows
        are gradeable."""
        p = tmp_path / "pp_board_20260902_170019.json"
        p.write_text("{}", encoding="utf-8")
        got = datetime.datetime.fromtimestamp(backfill.snapshot_time(p))
        assert (got.year, got.month, got.day) == (2026, 9, 2)
        assert (got.hour, got.minute) == (17, 0)

    def test_it_falls_back_to_mtime(self, tmp_path):
        p = tmp_path / "pp_board_garbage.json"
        p.write_text("{}", encoding="utf-8")
        assert backfill.snapshot_time(p) == pytest.approx(p.stat().st_mtime)

    def test_an_impossible_stamp_falls_back(self, tmp_path):
        p = tmp_path / "pp_board_20261399_995999.json"
        p.write_text("{}", encoding="utf-8")
        assert backfill.snapshot_time(p) == pytest.approx(p.stat().st_mtime)


class TestSlateDates:
    def test_it_uses_local_dates(self):
        """MLB's schedule is addressed by its own calendar date, and a 19:05
        Eastern start is already the next day in UTC. Bucketing on UTC here
        would ask the schedule for the wrong day."""
        rows = [{"league": MLB, "start_time": "2026-09-02T19:05:00-04:00"}]
        assert backfill.slate_dates(rows) == {"2026-09-02"}

    def test_other_leagues_are_ignored(self):
        rows = [{"league": "NFL", "start_time": "2026-09-02T19:05:00-04:00"}]
        assert backfill.slate_dates(rows, league=MLB) == set()

    def test_unparseable_rows_are_skipped_not_fatal(self):
        rows = [{"league": MLB, "start_time": "not a date"},
                {"league": MLB, "start_time": None},
                {"league": MLB, "start_time": "2026-09-02T19:05:00-04:00"}]
        assert backfill.slate_dates(rows) == {"2026-09-02"}

