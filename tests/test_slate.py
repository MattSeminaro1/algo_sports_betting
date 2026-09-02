"""The slate window: how far AHEAD a leg is allowed to be.

Added unattended by the agent daemon (c1fdfad) after UNDER Tre' Harris and
UNDER Carnell Tate -- both Sept-14 games -- landed in every top play on
2026-09-01. They were the highest-probability legs on the board, so they became
the partner for all three flashes at once, tying money up for two weeks.

Nothing verified that patch beyond "the Python parses". These are the tests it
should have had: the cutoff is a value nobody reviewed, and it decides which
legs can reach a bet slip.
"""

import datetime

import pytest

from batch_pickem.daily import _in_slate, _local_midnight, _slate_cutoff


class _Leg:
    """Minimal stand-in: _in_slate only reads `.player`."""

    def __init__(self, player):
        self.player = player

    def __repr__(self):
        return f"_Leg({self.player!r})"


class TestSlateCutoff:
    def test_is_two_local_midnights_out(self):
        assert _slate_cutoff() == _local_midnight(2)

    def test_is_in_the_future(self):
        assert _slate_cutoff() > datetime.datetime.now(datetime.timezone.utc)

    def test_tonight_is_inside_the_window(self):
        """The window must never exclude the slate it exists to protect."""
        assert _local_midnight(1) < _slate_cutoff()

    def test_the_window_is_between_one_and_three_days(self):
        """Pins the size, not just the ordering.

        Two days is a value the agent chose with no review. Widening it to a
        week would re-admit the NFL postings this exists to exclude; narrowing
        it below one day would drop tomorrow's games. Either is a decision, and
        this test makes it a deliberate one.
        """
        hours = (_slate_cutoff()
                 - datetime.datetime.now(datetime.timezone.utc)).total_seconds() / 3600
        assert 24 <= hours <= 72


class TestInSlate:
    def test_a_leg_two_weeks_out_is_dropped(self, monkeypatch):
        far = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=14)
        monkeypatch.setattr("batch_pickem.daily._start_map",
                            lambda: {"tre harris": far})
        assert _in_slate([_Leg("Tre' Harris")]) == []

    def test_a_leg_tonight_is_kept(self, monkeypatch):
        soon = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)
        monkeypatch.setattr("batch_pickem.daily._start_map",
                            lambda: {"jesus luzardo": soon})
        legs = [_Leg("Jesús Luzardo")]
        assert _in_slate(legs) == legs

    def test_it_drops_only_the_future_legs(self, monkeypatch):
        now = datetime.datetime.now(datetime.timezone.utc)
        monkeypatch.setattr("batch_pickem.daily._start_map", lambda: {
            "jesus luzardo": now + datetime.timedelta(hours=3),
            "tre harris": now + datetime.timedelta(days=14),
        })
        out = _in_slate([_Leg("Jesús Luzardo"), _Leg("Tre' Harris")])
        assert [l.player for l in out] == ["Jesús Luzardo"]

    def test_a_leg_with_no_start_time_is_KEPT(self, monkeypatch):
        """Deliberate: _apply_locks already drops these, naming the player.

        Dropping here too would remove the leg earlier and without a reason,
        making the disappearance harder to explain than the bug it prevents.
        """
        now = datetime.datetime.now(datetime.timezone.utc)
        monkeypatch.setattr("batch_pickem.daily._start_map",
                            lambda: {"someone else": now})
        legs = [_Leg("Unknown Player")]
        assert _in_slate(legs) == legs

    def test_an_empty_start_map_filters_NOTHING(self, monkeypatch):
        """A board with no start times must not silently empty the slate.

        Filtering on an empty map would drop every leg and report zero plays,
        which reads as "no edge today" rather than "the board lost its times".
        """
        monkeypatch.setattr("batch_pickem.daily._start_map", lambda: {})
        legs = [_Leg("A"), _Leg("B")]
        assert _in_slate(legs) == legs

    def test_the_boundary_is_exclusive_at_the_cutoff(self, monkeypatch):
        """A game starting exactly at the cutoff belongs to the NEXT slate."""
        monkeypatch.setattr("batch_pickem.daily._start_map",
                            lambda: {"edge case": _slate_cutoff()})
        assert _in_slate([_Leg("Edge Case")]) == []

    def test_a_game_just_inside_the_cutoff_survives(self, monkeypatch):
        monkeypatch.setattr(
            "batch_pickem.daily._start_map",
            lambda: {"edge case": _slate_cutoff() - datetime.timedelta(minutes=1)})
        legs = [_Leg("Edge Case")]
        assert _in_slate(legs) == legs
