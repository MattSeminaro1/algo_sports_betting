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


class TestTonightOnly:
    """`--tonight` must mean EVERY leg tonight, not just the first one.

    THE BUG, seen on the 2026-09-26 board. `_apply_locks` gated the flag on
    `earliest >= cutoff`, so an entry was only dropped when its FIRST game was
    already tomorrow. The day's top play paired Sam Leavitt (CFB, 18:30
    tonight) with two Indiana Fever legs starting 15:00 the NEXT DAY -- and
    survived `--tonight` untouched, because its earliest leg was tonight. The
    report's own "locks in 6h46m" hid it, reporting the earliest leg too.

    The slate check one line above already used `latest`; the tonight check
    being the odd one out was the whole defect.
    """

    @staticmethod
    def _play(minutes_out):
        from batch_pickem.corr_bets import Leg

        return Leg(league="MLB", player="P", team="T", stat="Hits", line=0.5,
                   side="over", prob=0.6, n_books=3, opp="O"), minutes_out

    def _run(self, monkeypatch, offsets_hours, tonight):
        """Build one play whose legs start at the given offsets, then lock it."""
        import batch_pickem.daily as d

        now = datetime.datetime.now(datetime.timezone.utc)
        names = [f"player {i}" for i in range(len(offsets_hours))]
        smap = {n: now + datetime.timedelta(hours=h)
                for n, h in zip(names, offsets_hours)}

        class P:
            def __init__(self):
                self.players = [n.title() for n in names]
                self.locks_in_min = None

        monkeypatch.setattr(d, "_start_map", lambda: smap)
        monkeypatch.setattr(d, "_board_fresh", lambda: True)
        d._PLAYS.clear()
        d._PLAYS.append(P())
        d._apply_locks(tonight_only=tonight)
        return list(d._PLAYS), dict(d._DROPS.get("reasons", {}))

    def test_an_all_tonight_entry_survives(self, monkeypatch):
        # OFFSETS MEASURED AGAINST THE CUTOFF, not against a wall clock.
        #
        # This was [3, 5] hours from now, which only both land inside tonight
        # when the suite runs before about 19:00 local -- `tonight` ends at
        # midnight CT. Run at 20:15 on 2026-09-29 the +5h leg fell at 01:15 the
        # next morning and was CORRECTLY dropped, so the test failed on working
        # code and would have failed every evening. It had been passing because
        # suites usually run in daylight.
        #
        # Anchoring on _tonight_cutoff() keeps the thing under test -- "every
        # leg is inside tonight" -- true at any hour.
        import batch_pickem.daily as d

        cutoff = d._tonight_cutoff()
        now = datetime.datetime.now(datetime.timezone.utc)
        hours_left = (cutoff - now).total_seconds() / 3600.0
        kept, _ = self._run(
            monkeypatch, [hours_left * 0.25, hours_left * 0.75], tonight=True)
        assert len(kept) == 1

    @staticmethod
    def _mixed_offsets():
        """Offsets for one leg TONIGHT and one TOMORROW, whatever the hour.

        Fixed offsets cannot express this. [5, 26] means "tonight and tomorrow"
        only while more than five hours remain before the cutoff -- run at 22:02
        local, `now + 5h` is already past midnight and BOTH legs are tomorrow, so
        the test failed on working code. Same fault as
        test_an_all_tonight_entry_survives, which was anchored on 2026-09-30; these
        two were left behind because the suite happened to run before 19:00 that
        day and they passed.
        """
        import datetime

        import batch_pickem.daily as d

        now = datetime.datetime.now(datetime.timezone.utc)
        hours_left = (d._tonight_cutoff() - now).total_seconds() / 3600.0
        # Half the remaining window is comfortably inside tonight; the cutoff
        # plus an hour is comfortably outside it.
        return [hours_left * 0.5, hours_left + 1.0]

    # THE REGRESSION. One leg tonight, one tomorrow -- this used to survive.
    def test_a_leg_tomorrow_disqualifies_the_whole_entry(self, monkeypatch):
        kept, reasons = self._run(monkeypatch, self._mixed_offsets(),
                                  tonight=True)

        assert kept == [], "an entry with a leg tomorrow survived --tonight"
        assert any("after tonight" in r for r in reasons), \
            f"dropped without naming why: {reasons}"

    def test_without_the_flag_a_mixed_entry_is_kept(self, monkeypatch):
        kept, _ = self._run(monkeypatch, self._mixed_offsets(), tonight=False)

        assert len(kept) == 1, "--tonight must be opt-in, not the default"

    def test_an_all_tomorrow_entry_is_still_dropped(self, monkeypatch):
        kept, _ = self._run(monkeypatch, [26, 28], tonight=True)

        assert kept == []
