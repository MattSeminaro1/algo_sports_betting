"""Calibration, and the discipline that keeps it from lying.

This project has twice been misled by a confident number computed on a big pile
of legs that came from almost no games -- once a 14-to-36 point calibration gap
off 112 legs that were all a single game. Every test here exists to keep that
from happening a third time.
"""

import pytest

from shared import calibration, db


@pytest.fixture()
def lines():
    """Insert straight into the tables v_closing_lines reads."""
    def add(game, player, stat, prob, value, book_line=0.5, match=1,
            date="2026-09-03"):
        con = db.connect()
        with db.write_lock:
            con.execute(
                """INSERT OR REPLACE INTO closing_lines(
                     game_id, player_id, stat_key, market, book_line,
                     fair_prob_over, n_books, dispersion, pp_line, pp_tier,
                     line_match, commence_time, observed_ts)
                   VALUES(?,?,?,'m',?,?,3,0.01,?,'standard',?,?,0)""",
                (game, player, stat, book_line, prob, book_line, match,
                 f"{date}T23:00:00Z"))
            con.execute(
                """INSERT OR REPLACE INTO outcomes(
                     game_id, player_id, stat_key, value, source, ingest_ts)
                   VALUES(?,?,?,?,'test',0)""",
                (game, player, stat, value))
            con.execute(
                "INSERT OR REPLACE INTO games(game_id, league, commence_time,"
                " ingest_ts) VALUES(?,?,?,0)",
                (game, game.split(":")[0], f"{date}T23:00:00Z"))
            con.commit()
    return add


def fill(add, games, per_game=4, prob=0.6, over=True):
    for g in range(games):
        for i in range(per_game):
            add(f"mlb:2026-09-03:g{g}", f"mlb:p{g}_{i}", "hits", prob,
                1.0 if over else 0.0)


# ------------------------------------------------------------- the games gate

def test_four_games_of_legs_is_reported_but_not_trusted(lines):
    """The exact failure that produced a 16-point 'finding' once before."""
    fill(lines, games=4, per_game=100)
    cov = calibration.coverage()
    assert cov["legs"] == 400
    assert cov["games"] == 4
    assert cov["trusted"] is False
    assert cov["games_needed"] == calibration.MIN_GAMES - 4
    assert "descriptive only" in calibration.summary()["verdict"]


def test_enough_games_flips_the_gate(lines):
    fill(lines, games=calibration.MIN_GAMES, per_game=2)
    cov = calibration.coverage()
    assert cov["games"] == calibration.MIN_GAMES
    assert cov["trusted"] is True and cov["games_needed"] == 0
    assert "descriptive only" not in calibration.summary()["verdict"]


def test_buckets_report_games_beside_legs(lines):
    """`n` is games. Showing legs next to it is what makes the gap visible."""
    fill(lines, games=3, per_game=50)
    b = calibration.buckets()[0]
    assert b["legs"] == 150
    assert b["n"] == 3


# --------------------------------------------------------------- line_match

def test_a_mismatched_line_is_excluded_entirely(lines):
    """A book's p(over 1.5) is not an opinion about a line of 0.5.

    Including it is not a small inaccuracy, it is a category error -- and it
    silently inflates the sample, which is the part that does damage.
    """
    fill(lines, games=3, per_game=5)
    for i in range(40):
        lines("mlb:2026-09-03:junk", f"mlb:x{i}", "hits", 0.9, 0.0,
              book_line=1.5, match=0)
    cov = calibration.coverage()
    assert cov["legs"] == 15                 # the mismatched 40 never counted
    assert cov["games"] == 3
    assert cov["joined_legs"] == 55          # ...but they are visible as joined
    assert cov["line_matched"] == 15


# ------------------------------------------------------------- the arithmetic

def test_a_perfectly_calibrated_book_shows_no_gap(lines):
    """60% predicted, 60% observed: gap zero, whatever the sample size."""
    for g in range(calibration.MIN_GAMES):
        for i in range(10):
            lines(f"mlb:2026-09-03:g{g}", f"mlb:p{g}_{i}", "hits", 0.6,
                  1.0 if i < 6 else 0.0)
    s = calibration.summary()
    assert s["trusted"] is True
    assert s["buckets"][0]["gap"] == pytest.approx(0.0, abs=1e-9)
    assert s["verdict"] == "books are well calibrated here"


def test_a_biased_book_is_named_and_signed(lines):
    """Predicted 60%, happened 20%: the books are running HIGH on overs."""
    for g in range(calibration.MIN_GAMES):
        for i in range(10):
            lines(f"mlb:2026-09-03:g{g}", f"mlb:p{g}_{i}", "hits", 0.6,
                  1.0 if i < 2 else 0.0)
    s = calibration.summary()
    assert s["bias"] == pytest.approx(-0.4, abs=1e-9)
    assert "high on overs" in s["verdict"]


# ---------------------------------------------------------------- edge test

def test_excess_is_zero_when_the_book_is_simply_right(lines):
    """The trap the table exists to defuse.

    A book 30 points off 0.5 has its side land ~80% of the time. That is the
    definition of the band, not evidence of anything. `excess` subtracts the
    book's own forecast, and against a calibrated book it must be zero even
    though `book_side_hit` is high.
    """
    for g in range(10):
        for i in range(10):
            lines(f"mlb:2026-09-03:g{g}", f"mlb:p{g}_{i}", "hits", 0.8,
                  1.0 if i < 8 else 0.0)
    row = [r for r in calibration.edge_test() if r["legs"]][0]
    assert row["book_side_hit"] == pytest.approx(0.8)
    assert row["book_said"] == pytest.approx(0.8)
    assert row["excess"] == pytest.approx(0.0, abs=1e-9)


def test_excess_catches_a_book_that_is_beatable(lines):
    for g in range(10):
        for i in range(10):
            lines(f"mlb:2026-09-03:g{g}", f"mlb:p{g}_{i}", "hits", 0.8,
                  1.0 if i < 10 else 0.0)
    row = [r for r in calibration.edge_test() if r["legs"]][0]
    assert row["excess"] == pytest.approx(0.2, abs=1e-9)


# ----------------------------------------------------------------- coverage

def test_coverage_explains_an_empty_join_rather_than_shrugging():
    cov = calibration.coverage()
    assert cov["legs"] == 0 and cov["trusted"] is False
    # The verdict names the tier it is about: summary() defaults to standard,
    # because pooled is 72% demon and answers a question nothing bets on.
    assert calibration.summary()["verdict"] == (
        "nothing to compare yet at standard tier")
    assert cov["why"]


def test_coverage_describes_a_shortfall_not_an_emptiness(lines):
    """When games DO overlap, the diagnosis must be 'short', not 'empty'.

    The join reads `outcomes`; the empty-side branch reads `graded_legs`, which
    additionally needs a board row. Checking emptiness first let it announce
    "nothing is graded" while sitting on eight comparable legs.
    """
    fill(lines, games=2)
    cov = calibration.coverage()
    assert cov["legs"] == 8 and cov["games"] == 2
    assert "short" in cov["why"] and "offset" in cov["why"]
    assert "nothing is graded" not in cov["why"]


def test_coverage_says_no_overlap_when_there_genuinely_is_none(lines):
    """Both sides populated, zero shared games -- the one that means broken."""
    lines("mlb:2026-09-03:a", "mlb:p1", "hits", 0.6, 1.0)
    con = db.connect()
    with db.write_lock:
        con.execute("DELETE FROM outcomes")
        con.execute(
            """INSERT INTO graded_legs(projection_id, game_id, player_id,
                 stat_key, line, value, over_hit, is_push, board_seen_ts,
                 graded_ts) VALUES('p','mlb:2026-08-01:z','mlb:q','hits',
                 0.5, 1.0, 1, 0, 0, 0)""")
        con.commit()
    cov = calibration.coverage()
    assert cov["games"] == 0
    assert "NO game has both" in cov["why"]


def test_by_rejects_a_dimension_it_cannot_serve(lines):
    fill(lines, games=2)
    assert calibration.by("nonsense") == []
    assert calibration.by("game_id; DROP TABLE outcomes") == []
    assert db.connect().execute(
        "SELECT 1 FROM sqlite_master WHERE name='outcomes'").fetchone()


def test_by_league_reads_the_prefix_of_the_game_id(lines):
    fill(lines, games=3)
    rows = calibration.by("league")
    assert [r["bucket"] for r in rows] == ["mlb"]
    assert rows[0]["n"] == 3
