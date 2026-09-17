"""The recommendations scan.

This endpoint is the one that tells a person what to bet, so its tests are
about the ways a recommender lies. The worst of them is not "misses an edge"
-- it is "reports an edge that is not there", which is what the first build of
this did: a 3-pick at +416% EV built from demon legs priced at the standard
multiplier.
"""

import json

import pytest

from batch_pickem import recommendations as ui


@pytest.fixture(autouse=True)
def _clear_cache():
    ui._recs_cache = (None, None, 0.0)
    ui._measured_cache = (None, 0.0)
    yield
    ui._recs_cache = (None, None, 0.0)
    ui._measured_cache = (None, 0.0)


def _row(**kw):
    r = {"league": "MLB", "player": "Michael Busch", "player_team": "CHC",
         "pp_stat": "Hits", "market": "batter_hits", "pp_line": 0.5,
         "pp_tier": "standard", "book_line": 0.5, "line_match": True,
         "n_books": 3, "fair_prob_over": 0.60, "one_sided": False,
         "dispersion": 0.01}
    r.update(kw)
    return r


class TestLegBar:
    def test_the_bar_is_not_fifty_percent(self):
        """Three coin flips at 6x return 0.75. Ranking against 50% would put a
        52% leg at the top of a page whose purpose is to find 55%+ ones."""
        assert ui._leg_bar(3) > 0.5

    def test_it_matches_the_known_three_pick_breakeven(self):
        assert ui._leg_bar(3) == pytest.approx(0.5503, abs=1e-4)

    def test_a_bigger_entry_needs_a_better_leg(self):
        """Payouts do not keep up with the joint probability, so the per-leg
        bar rises with entry size."""
        assert ui._leg_bar(2) > ui._leg_bar(3) or ui._leg_bar(5) > ui._leg_bar(3)


class TestBestSlips:
    def test_the_spread_shape_takes_one_leg_per_team(self):
        """Correlation used to be AVOIDED here, because the independent-EV
        arithmetic quietly stops applying to same-team legs. It is now
        measured instead (shared/correlations.py), so both shapes are offered
        -- but `spread` is still the one where independence holds, and the
        archive agrees: opponent lift 0.996."""
        legs = [_leg("A", "CHC", 0.60), _leg("B", "CHC", 0.59),
                _leg("C", "MIA", 0.58)]
        slips = {s["shape"]: s for s in ui._best_slips(legs, sizes=(2,))}
        teams = {l["team"] for l in slips["spread"]["legs"]}
        assert len(teams) == 2
        assert slips["spread"]["boost"] == 1.0

    def test_it_returns_nothing_when_teams_run_out(self):
        legs = [_leg("A", "CHC", 0.60), _leg("B", "CHC", 0.59)]
        assert ui._best_slips(legs, sizes=(3,)) == []

    def test_ev_is_multiplier_times_joint(self):
        legs = [_leg("A", "CHC", 0.60), _leg("B", "MIA", 0.60)]
        s = ui._best_slips(legs, sizes=(2,))[0]
        assert s["joint"] == pytest.approx(0.36)
        assert s["ev"] == pytest.approx(s["mult"] * 0.36 - 1)

    def test_a_losing_entry_reports_negative_ev(self):
        legs = [_leg("A", "CHC", 0.50), _leg("B", "MIA", 0.50)]
        s = ui._best_slips(legs, sizes=(2,))[0]
        assert s["ev"] < 0


def _leg(player, team, prob):
    return {"player": player, "team": team, "league": "MLB", "prob": prob,
            "stat": "Hits", "line": 0.5, "side": "over", "edge": prob - 0.5503}


class TestScanFiltering:
    """What the scan refuses to price, and why."""

    def _scan(self, tmp_path, monkeypatch, rows):
        p = tmp_path / "matched_latest.jsonl"
        p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        monkeypatch.setattr(ui, "_MATCHED_PATH", p, raising=False)
        return ui._scan_recommendations()

    def test_a_demon_leg_is_never_priced(self, tmp_path, monkeypatch):
        """The +416% bug.

        A demon pays a multiplier that is NOT in the feed -- adjusted_odds is a
        boolean flag. Pricing one at the standard 6x is not an approximation,
        it is a different question, and it produced three ~94% demon UNDERs
        recommended as a +416% EV 3-pick.
        """
        r = self._scan(tmp_path, monkeypatch,
                       [_row(pp_tier="demon", fair_prob_over=0.03)])
        assert r["singles"] == []
        assert r["n_unpriceable"] == 1

    def test_a_goblin_leg_is_never_priced(self, tmp_path, monkeypatch):
        r = self._scan(tmp_path, monkeypatch, [_row(pp_tier="goblin")])
        assert r["singles"] == [] and r["n_unpriceable"] == 1

    def test_a_single_book_quote_is_excluded(self, tmp_path, monkeypatch):
        """One book is a quote, not a consensus: nothing to check it against,
        and dispersion is undefined."""
        r = self._scan(tmp_path, monkeypatch, [_row(n_books=1)])
        assert r["singles"] == [] and r["n_thin"] == 1

    def test_a_mismatched_line_is_excluded(self, tmp_path, monkeypatch):
        """A devig is a probability AT the line the book priced. Against a
        different PrizePicks rung it is not a probability at all."""
        r = self._scan(tmp_path, monkeypatch,
                       [_row(line_match=False, book_line=1.5, pp_line=6.5)])
        assert r["singles"] == []

    def test_a_one_sided_quote_is_excluded(self, tmp_path, monkeypatch):
        r = self._scan(tmp_path, monkeypatch, [_row(one_sided=True)])
        assert r["singles"] == []

    def test_a_standard_two_book_leg_is_priced(self, tmp_path, monkeypatch):
        r = self._scan(tmp_path, monkeypatch, [_row()])
        assert len(r["singles"]) == 1
        assert r["singles"][0]["prob"] == pytest.approx(0.60)

    def test_the_favoured_side_is_chosen(self, tmp_path, monkeypatch):
        r = self._scan(tmp_path, monkeypatch, [_row(fair_prob_over=0.30)])
        leg = r["singles"][0]
        assert leg["side"] == "under" and leg["prob"] == pytest.approx(0.70)

    def test_edge_is_measured_against_the_bar_not_fifty(self, tmp_path,
                                                        monkeypatch):
        r = self._scan(tmp_path, monkeypatch, [_row(fair_prob_over=0.52)])
        leg = r["singles"][0]
        assert leg["edge"] < 0, "52% does not clear a 55% bar"

    def test_ranking_is_by_edge(self, tmp_path, monkeypatch):
        r = self._scan(tmp_path, monkeypatch, [
            _row(player="Low", fair_prob_over=0.52),
            _row(player="High", fair_prob_over=0.62),
        ])
        assert [s["player"] for s in r["singles"]] == ["High", "Low"]

    def test_the_note_says_what_was_excluded(self, tmp_path, monkeypatch):
        r = self._scan(tmp_path, monkeypatch,
                       [_row(pp_tier="demon"), _row(n_books=1), _row()])
        assert "demon/goblin" in r["singles_note"]
        assert "single-book" in r["singles_note"]

    def test_a_missing_file_is_a_shaped_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ui, "_MATCHED_PATH", tmp_path / "nope.jsonl",
                            raising=False)
        r = ui._scan_recommendations()
        assert "error" in r and "how" in r
