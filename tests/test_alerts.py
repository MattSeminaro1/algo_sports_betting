"""The alert layer, which must not go off.

An alert saying "place this bet" is a recommendation with money behind it, and
this project's own measurements say every entry shape currently returns -26% to
-43%. So the tests here are almost entirely about refusal: off unless
configured, silent unless backtested, and a dry run that leaves no trace.

The subtlest one is `test_a_dry_run_records_nothing`. If a dry run marked
candidates as seen, every pending opportunity would be deduplicated away and
the first real run after enabling would be silent -- exactly when the feature
has to work.
"""

import pytest

from shared import alerts


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setattr(alerts, "enabled", lambda: False)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(alerts, "enabled", lambda: True)


def _cand(rule="edge_leg", key="k1"):
    return {"rule": rule, "key": key, "title": "t", "detail": "d"}


class TestDisabledByDefault:
    def test_absent_config_means_off(self, monkeypatch):
        monkeypatch.setattr("shared.config._load_local", lambda: {})
        assert alerts.enabled() is False

    def test_explicit_false_means_off(self, monkeypatch):
        monkeypatch.setattr("shared.config._load_local",
                            lambda: {"alerts_enabled": False})
        assert alerts.enabled() is False

    def test_an_unreadable_config_means_off(self, monkeypatch):
        """Failing open would mean a broken config file starts sending."""
        def _boom():
            raise RuntimeError("bad json")
        monkeypatch.setattr("shared.config._load_local", _boom)
        assert alerts.enabled() is False

    def test_it_takes_an_explicit_true(self, monkeypatch):
        monkeypatch.setattr("shared.config._load_local",
                            lambda: {"alerts_enabled": True})
        assert alerts.enabled() is True


class TestDedup:
    def test_a_dry_run_records_nothing(self):
        """The subtle one. Recording during a dry run would mark every pending
        opportunity as seen, and the first real run after enabling would find
        nothing left to say."""
        cands = [_cand()]
        assert alerts.unseen(cands) == cands
        assert alerts.unseen(cands) == cands     # still unseen; nothing stored
        assert alerts.history() == []

    def test_recording_suppresses_a_repeat(self):
        cands = [_cand()]
        alerts.record(cands)
        assert alerts.unseen(cands) == []

    def test_a_different_opportunity_still_fires(self):
        alerts.record([_cand(key="k1")])
        assert len(alerts.unseen([_cand(key="k2")])) == 1

    def test_the_same_key_under_a_different_rule_is_distinct(self):
        alerts.record([_cand(rule="a", key="k")])
        assert len(alerts.unseen([_cand(rule="b", key="k")])) == 1

    def test_recording_is_idempotent(self):
        alerts.record([_cand()])
        alerts.record([_cand()])
        assert len(alerts.history()) == 1


class TestEvaluate:
    def test_a_broken_rule_does_not_hide_the_others(self, monkeypatch):
        def _boom():
            raise RuntimeError("rule exploded")
        monkeypatch.setitem(alerts.RULES, "broken",
                            {"description": "x", "candidates": _boom,
                             "backtest": lambda: {}})
        out = alerts.evaluate()
        assert any(c.get("error") for c in out)

    def test_a_broken_rule_is_reported_not_swallowed(self, monkeypatch):
        monkeypatch.setattr(alerts, "RULES", {
            "broken": {"description": "x",
                       "candidates": lambda: (_ for _ in ()).throw(
                           ValueError("nope")),
                       "backtest": lambda: {}}})
        out = alerts.evaluate()
        assert len(out) == 1 and out[0]["error"]
        assert "nope" in out[0]["detail"]

    def test_one_rule_can_be_selected(self, monkeypatch):
        monkeypatch.setattr(alerts, "RULES", {
            "a": {"description": "", "candidates": lambda: [_cand("a", "1")],
                  "backtest": lambda: {}},
            "b": {"description": "", "candidates": lambda: [_cand("b", "1")],
                  "backtest": lambda: {}}})
        assert {c["rule"] for c in alerts.evaluate("a")} == {"a"}


class TestBacktestGate:
    def test_a_rule_with_no_history_is_not_ready(self, monkeypatch):
        from shared import linestore
        monkeypatch.setattr(linestore, "graded_lines", lambda **k: [])
        b = alerts.backtest("edge_leg")["edge_leg"]
        assert b["ready"] is False
        assert "ever met this rule" in b["why"]

    def test_a_thin_sample_is_not_ready(self, monkeypatch):
        """Legs inside one game are correlated, so a handful of legs from one
        night is not a track record however good it looks."""
        from shared import linestore
        rows = [{"fair_prob_over": 0.9, "n_books": 3, "pp_tier": "standard",
                 "stat_key": "hits", "value": 2.0, "book_line": 0.5,
                 "game_id": "g1"}] * 10
        monkeypatch.setattr(linestore, "graded_lines", lambda **k: rows)
        b = alerts.backtest("edge_leg")["edge_leg"]
        assert b["hit_rate"] == 1.0, "it did win every time"
        assert b["ready"] is False, "and that still is not evidence"
        assert "games" in b["why"]

    def test_a_losing_rule_is_not_ready(self, monkeypatch):
        from shared import linestore
        rows = [{"fair_prob_over": 0.9, "n_books": 3, "pp_tier": "standard",
                 "stat_key": "hits", "value": 0.0, "book_line": 0.5,
                 "game_id": f"g{i}"}
                for i in range(500)]
        monkeypatch.setattr(linestore, "graded_lines", lambda **k: rows)
        b = alerts.backtest("edge_leg")["edge_leg"]
        assert b["beats_bar"] is False and b["ready"] is False

    def test_a_proven_rule_is_ready(self, monkeypatch):
        from shared import linestore
        rows = [{"fair_prob_over": 0.9, "n_books": 3, "pp_tier": "standard",
                 "stat_key": "hits", "value": 2.0, "book_line": 0.5,
                 "game_id": f"g{i}"}
                for i in range(500)]
        monkeypatch.setattr(linestore, "graded_lines", lambda **k: rows)
        b = alerts.backtest("edge_leg")["edge_leg"]
        assert b["ready"] is True and b["beats_bar"] is True

    def test_the_bar_is_the_three_pick_breakeven_not_fifty(self, monkeypatch):
        from shared import linestore
        rows = [{"fair_prob_over": 0.9, "n_books": 3, "pp_tier": "standard",
                 "stat_key": "hits",
                 "value": 2.0 if i % 100 < 52 else 0.0, "book_line": 0.5,
                 "game_id": f"g{i}"} for i in range(500)]
        monkeypatch.setattr(linestore, "graded_lines", lambda **k: rows)
        b = alerts.backtest("edge_leg")["edge_leg"]
        assert 0.50 < b["hit_rate"] < 0.5503
        assert b["beats_bar"] is False, "52% beats a coin flip and still loses"


class TestBacktestGradesWithThePushRules:
    """The gate graded with a bare `value > line`, which is corr_bets._hit --
    the comparison batch_pickem/pushes.py exists to replace.

    A leg landing exactly on a whole-number line is neither a win nor a loss:
    it voids and the entry re-prices a size down. Graded here it counted as a
    LOSS, and sat in the denominator besides, so the measured hit rate fell by
    more than the push rate. That is conservative -- it can only refuse a rule,
    never enable one -- but this is the function that decides whether the alert
    layer may start telling someone to place bets, and it should be measuring
    the thing it claims to measure.
    """

    def _rows(self, monkeypatch, values, line=2.0):
        from shared import linestore
        rows = [{"fair_prob_over": 0.9, "n_books": 3, "pp_tier": "standard",
                 "stat_key": "pitcher strikeouts", "value": v,
                 "book_line": line, "game_id": f"g{i}"}
                for i, v in enumerate(values)]
        monkeypatch.setattr(linestore, "graded_lines", lambda **k: rows)
        return alerts.backtest("edge_leg")["edge_leg"]

    def test_a_push_is_not_graded_as_a_loss(self, monkeypatch):
        """400 legs: 200 clear the line, 200 land exactly on it. The decided
        legs went 200 for 200, which is 100% -- not 50%."""
        b = self._rows(monkeypatch, [3.0] * 200 + [2.0] * 200)
        assert b["hit_rate"] == 1.0

    def test_a_push_is_not_a_trial(self, monkeypatch):
        """`legs` gates readiness against MIN_BACKTEST_LEGS, so counting
        pushes there credits the rule with evidence it does not have."""
        b = self._rows(monkeypatch, [3.0] * 200 + [2.0] * 200)
        assert b["legs"] == 200
        assert b["pushed"] == 200

    def test_an_all_push_sample_is_not_ready_and_does_not_divide_by_zero(
            self, monkeypatch):
        b = self._rows(monkeypatch, [2.0] * 500)
        assert b["ready"] is False
        assert b["hit_rate"] is None
        assert b["legs"] == 0 and b["pushed"] == 500

    def test_a_half_point_line_is_unaffected(self, monkeypatch):
        """The ordinary case must cost nothing: a half-point line on an
        integer stat cannot push, so every leg stays a trial."""
        b = self._rows(monkeypatch, [2.0] * 300 + [0.0] * 200, line=0.5)
        assert b["legs"] == 500 and b["pushed"] == 0
        assert b["hit_rate"] == pytest.approx(0.6)


class TestCurrentState:
    def test_the_shipped_rule_is_not_ready_today(self):
        """The archive spans six slates. Nothing here has earned a
        notification yet, and the system should say so rather than let an
        enthusiastic default speak for it."""
        b = alerts.backtest("edge_leg")["edge_leg"]
        assert b["ready"] is False

    def test_evaluation_is_always_safe_to_run(self):
        alerts.evaluate()
        assert alerts.history() == []

