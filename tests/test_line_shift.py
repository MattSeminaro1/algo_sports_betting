"""Line-shift pricing: P(over) at a PrizePicks line the books did not quote.

batch_pickem/line_shift.py. The properties that matter, each pinned here:
the three methods reproduce the book's own price at the book's line; they move
in the right direction as the PrizePicks line moves; the guards fire on the
shapes that are usually news; and nothing reaches corr_bets unless a person
turns it on.
"""

from __future__ import annotations

import json
import math

import pytest

from batch_pickem import corr_bets, line_shift
from batch_pickem.match import match_board
from shared import config
from shared.quotes import BookLine

SPREADS = {f: {"c": c, "games": 0, "rows": 0, "source": "seed"}
           for f, c in line_shift.SEED_C.items()}


class TestMethods:
    def test_normal_returns_the_book_price_at_the_book_line(self):
        p, _sd = line_shift.normal_shift(32.5, 0.55, 32.5, 3.8)
        assert p == pytest.approx(0.55, abs=1e-6)

    def test_normal_moves_the_right_way(self):
        """An easier over (lower PrizePicks line) is likelier to land."""
        lower, _ = line_shift.normal_shift(32.5, 0.5, 29.5, 3.8)
        higher, _ = line_shift.normal_shift(32.5, 0.5, 35.5, 3.8)
        assert lower > 0.5 > higher

    def test_poisson_round_trips_at_the_book_line(self):
        assert line_shift.poisson_shift(3.5, 0.45, 3.5) == pytest.approx(
            0.45, abs=1e-4)

    def test_poisson_moves_the_right_way(self):
        assert line_shift.poisson_shift(4.5, 0.5, 3.5) > 0.5
        assert line_shift.poisson_shift(4.5, 0.5, 5.5) < 0.5

    def test_bracket_interpolates_between_the_books(self):
        p = line_shift.bracket({30.5: 0.55, 34.5: 0.45}, 32.5)
        assert p == pytest.approx(0.5, abs=1e-6)

    def test_bracket_needs_both_sides(self):
        assert line_shift.bracket({30.5: 0.55, 31.5: 0.5}, 32.5) is None

    def test_a_crossed_ladder_is_not_interpolated(self):
        """Price RISING with the line is two books disagreeing about more than
        the line; a slope read off it would be invented."""
        assert line_shift.bracket({30.5: 0.45, 34.5: 0.55}, 32.5) is None

    def test_stats_are_routed_to_the_right_family(self):
        assert line_shift.family("Receiving Yards", 4.5) == "yards"
        assert line_shift.family("Pts+Rebs", 22.5) == "points"
        assert line_shift.family("Receptions", 4.5) == "count"
        assert line_shift.family("Pitching Outs", 15.5) == "other"


class TestGuards:
    def test_a_small_gap_with_one_book_passes(self):
        assert line_shift.guard(31.5, 32.5, "normal", 1) is None

    def test_a_large_gap_is_news(self):
        """Mahomes rush yards, 2026-10-14: PrizePicks 15.5, bet365 11.5."""
        assert line_shift.guard(15.5, 11.5, "normal", 1) == "gap_too_large"

    def test_a_medium_gap_needs_a_second_book(self):
        assert (line_shift.guard(28.5, 32.5, "normal", 1)
                == "single_book_large_gap")
        assert line_shift.guard(28.5, 32.5, "normal", 2) is None

    def test_whole_number_lines_wait_for_push_pricing(self):
        assert line_shift.guard(5.0, 5.5, "poisson", 3) == "push_unpriced"

    def test_a_stale_quote_is_refused(self):
        assert line_shift.guard(31.5, 32.5, "normal", 2,
                                max_age_s=7200) == "stale_quote"

    def test_a_bracket_is_exempt_from_the_gap_rule(self):
        assert line_shift.guard(15.5, 11.5, "bracket", 2) is None


def _bl(book, point, over, under, age=None):
    return BookLine(book=book, player="Bo Melton", market="player_reception_yds",
                    point=point, over_american=over, under_american=under,
                    age_s=age)


class TestMatcher:
    ROW = {"league": "NFL", "stat_type": "Receiving Yards",
           "line_score": 15.5, "player_display_name": "Bo Melton",
           "tier": "standard", "player_team": "GB"}

    def test_an_exact_line_gets_no_shift(self):
        idx = {("bo melton", "player_reception_yds"): [
            _bl("bet365", 15.5, -110, -110)]}
        [m] = match_board([self.ROW], idx, spreads=SPREADS)
        assert m.line_match and m.shift_prob_over is None

    def test_a_mismatched_line_is_shifted_and_its_book_price_kept(self):
        idx = {("bo melton", "player_reception_yds"): [
            _bl("bet365", 16.5, -110, -110)]}
        [m] = match_board([self.ROW], idx, spreads=SPREADS)
        assert not m.line_match
        assert m.fair_prob_over == pytest.approx(0.5)     # still AT 16.5
        assert m.shift_method == "normal"
        assert m.shift_prob_over > 0.5                    # 15.5 is easier
        assert m.shift_guard is None

    def test_two_books_either_side_bracket(self):
        idx = {("bo melton", "player_reception_yds"): [
            _bl("bet365", 13.5, -130, 110), _bl("draftkings", 17.5, 110, -130)]}
        [m] = match_board([self.ROW], idx, spreads=SPREADS)
        assert m.shift_method == "bracket"
        assert 0.4 < m.shift_prob_over < 0.6


class TestTheGate:
    def _matched(self, tmp_path, monkeypatch, rows):
        p = tmp_path / "matched.jsonl"
        p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        monkeypatch.setattr(corr_bets, "MATCHED_JSONL", p)

    ROW = {"league": "NFL", "player": "Bo Melton", "player_team": "GB",
           "pp_stat": "Receiving Yards", "pp_line": 15.5, "pp_tier": "standard",
           "line_match": False, "fair_prob_over": 0.5, "fair_prob_under": 0.5,
           "n_books": 1, "shift_prob_over": 0.58, "shift_guard": None}

    def test_off_by_default(self, tmp_path, monkeypatch):
        self._matched(tmp_path, monkeypatch, [self.ROW])
        cfg = tmp_path / "config.local.json"
        cfg.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(config, "LOCAL_CONFIG", cfg)
        assert corr_bets.load_legs() == []

    def test_on_uses_the_shifted_price(self, tmp_path, monkeypatch):
        self._matched(tmp_path, monkeypatch, [self.ROW])
        [leg] = corr_bets.load_legs(line_shift=True)
        assert leg.side == "over" and leg.prob == pytest.approx(0.58)

    def test_a_guarded_leg_stays_out_even_when_on(self, tmp_path, monkeypatch):
        self._matched(tmp_path, monkeypatch,
                      [{**self.ROW, "shift_guard": "gap_too_large"}])
        assert corr_bets.load_legs(line_shift=True) == []

    def test_only_a_literal_true_turns_it_on(self, tmp_path, monkeypatch):
        cfg = tmp_path / "config.local.json"
        monkeypatch.setattr(config, "LOCAL_CONFIG", cfg)
        for v in ("true", 1, "yes"):
            cfg.write_text(json.dumps({"line_shift_legs": v}), encoding="utf-8")
            assert config.get_line_shift_legs() is False
        cfg.write_text(json.dumps({"line_shift_legs": True}), encoding="utf-8")
        assert config.get_line_shift_legs() is True


class TestForwardRecord:
    def test_closing_lines_keep_the_shift(self):
        from shared import db, linestore
        linestore.record_many([{
            "game_id": "g1", "player_id": "p1", "stat_key": "receiving yards",
            "book_line": 16.5, "fair_prob_over": 0.5, "pp_line": 15.5,
            "pp_tier": "standard", "line_match": False,
            "commence_time": "2099-01-01T00:00:00Z",
            "shift_prob_over": 0.58, "shift_method": "normal",
            "shift_sd": 15.4, "shift_guard": None}])
        row = db.connect().execute(
            "SELECT shift_prob_over, shift_method FROM closing_lines "
            "WHERE game_id = 'g1'").fetchone()
        assert tuple(row) == (0.58, "normal")


class TestNegativeBinomial:
    """2026-10-15: counts are overdispersed, so the Poisson ran 4-5 points
    overconfident (predicted 0.81 / hit 0.76). A negative binomial with r fitted
    on exact-line rows moved that to 0.80 / 0.81 on the mismatched backtest."""

    def test_round_trips_at_the_book_line(self):
        assert line_shift.negbin_shift(3.5, 0.45, 3.5, 3.0) == pytest.approx(
            0.45, abs=1e-4)

    def test_moves_the_right_way(self):
        assert line_shift.negbin_shift(4.5, 0.5, 3.5, 3.0) > 0.5
        assert line_shift.negbin_shift(4.5, 0.5, 5.5, 3.0) < 0.5

    def test_less_confident_than_poisson_away_from_the_line(self):
        """The point of the change: the same book price says less about a
        line two rungs away when the count is overdispersed."""
        nb = line_shift.negbin_shift(2.5, 0.5, 0.5, 3.0)
        po = line_shift.poisson_shift(2.5, 0.5, 0.5)
        assert 0.5 < nb < po

    def test_huge_r_is_poisson(self):
        assert line_shift.negbin_shift(2.5, 0.5, 0.5, 1e6) == pytest.approx(
            line_shift.poisson_shift(2.5, 0.5, 0.5), abs=1e-3)

    def test_price_routes_by_the_league_fit(self):
        disp = {"pooled": 3.0, "by_league": {"NHL": 1e6}}
        mlb = line_shift.price("Hits", 1.5, 0.5, 0.6, {0.5: 0.6}, 2, SPREADS,
                               league="MLB", dispersion=disp)
        nhl = line_shift.price("Goals", 1.5, 0.5, 0.3, {0.5: 0.3}, 2, SPREADS,
                               league="NHL", dispersion=disp)
        assert mlb.method == "negbin" and nhl.method == "poisson"

    def test_the_fit_finds_overdispersion_and_its_absence(self):
        import random
        rng = random.Random(7)

        def rows(sample):
            out = []
            for i in range(400):
                v = sample()
                # book line 1.5 priced at the true P(X > 1.5) of the generator
                out.append(("L", 1.5, true_p, v, f"g{i % 40}"))
            return out

        lam = 1.8
        true_p = 1 - sum(math.exp(-lam) * lam ** k / math.factorial(k)
                         for k in range(2))

        def poisson():
            k, p, u = 0, math.exp(-lam), rng.random()
            c = p
            while u > c:
                k += 1; p *= lam / k; c += p
            return k
        assert line_shift._best_r(rows(poisson)) >= 12

        r_true = 1.0  # strongly overdispersed: gamma-Poisson mixture
        def mixed():
            g = rng.gammavariate(r_true, lam / r_true)
            k, p, u = 0, math.exp(-g), rng.random()
            c = p
            while u > c and k < 200:
                k += 1; p *= g / k; c += p
            return k
        pm = line_shift._nb_pmf(lam, r_true, 1)
        true_p = 1 - sum(pm)
        assert line_shift._best_r(rows(mixed)) <= 3

    def test_the_fit_is_cached(self, tmp_path):
        line_shift._FIT_CACHE.clear()
        a = line_shift.fit_dispersion(tmp_path / "none.db")
        b = line_shift.fit_dispersion(tmp_path / "none.db")
        assert a is b and a["source"] == "seed"
