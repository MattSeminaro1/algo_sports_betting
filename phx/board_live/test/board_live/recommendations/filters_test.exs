defmodule BoardLive.Recommendations.FiltersTest do
  @moduledoc """
  The three narrowings, and the two properties that matter more than any of
  them individually:

    * OFF BY DEFAULT. A filter that survives a page load, or that a typo can
      switch on, silently shrinks the board and looks exactly like a quiet
      slate.
    * NARROWING ONLY. None of these may show something the unfiltered tab
      would not -- in particular `:legs` must not reach past
      BoardLive.Recommendations.Shortlist's measured @sizes.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Recommendations.Filters

  describe "default/0" do
    test "nothing is narrowed" do
      assert Filters.default() == %{to_game: :any, legs: :any, correlation: :any}
      refute Filters.active?(Filters.default())
    end

    test "describe/1 says nothing when nothing is on" do
      assert Filters.describe(Filters.default()) == nil
    end

    test "any single choice makes it active" do
      for {k, v} <- [{"to_game", "6"}, {"legs", "2"}, {"correlation", "correlated"}] do
        assert Filters.active?(Filters.put(Filters.default(), k, v)),
               "#{k}=#{v} narrows the board and must be announced"
      end
    end
  end

  # A FILTER IS A VIEW. Garbage in it must widen to everything, never raise:
  # a crashing LiveView over a dropdown value is a far worse outcome than
  # ignoring the value.
  describe "put/3 refuses to fail" do
    test "an unknown key is ignored" do
      assert Filters.put(Filters.default(), "nonsense", "7") == Filters.default()
    end

    test "an unparseable value falls back to :any" do
      for v <- ["", "abc", "6h", "2.5", nil] do
        assert Filters.put(Filters.default(), "to_game", v).to_game == :any
        assert Filters.put(Filters.default(), "legs", v).legs == :any
        assert Filters.put(Filters.default(), "correlation", v).correlation == :any
      end
    end

    test "an out-of-range number falls back to :any rather than being honoured" do
      assert Filters.put(Filters.default(), "to_game", "999").to_game == :any
      assert Filters.put(Filters.default(), "legs", "6").legs == :any
    end

    test "the offered choices all round-trip" do
      for h <- Filters.hour_choices() do
        assert Filters.put(Filters.default(), "to_game", to_string(h)).to_game == h
      end

      for n <- Filters.size_choices() do
        assert Filters.put(Filters.default(), "legs", to_string(n)).legs == n
      end
    end
  end

  describe "sizes/2 narrows and never widens" do
    test "no filter leaves the caller's own range alone" do
      assert Filters.sizes(Filters.default(), 2..3) == 2..3
    end

    test "a chosen size becomes that size only" do
      assert Filters.sizes(%{legs: 3}, 2..3) == 3..3
    end

    # THE GUARD THAT MATTERS. Shortlist caps at 2..3 because 4- and 6-leg
    # entries lost money over 43 placed entries. A UI control that could
    # reach past that would be routing around the measurement.
    test "a size outside the allowed range cannot be forced in" do
      assert Filters.sizes(%{legs: 6}, 2..3) == 2..3
      assert Filters.sizes(%{legs: 4}, 2..3) == 2..3
    end
  end

  describe "legs/2 -- the hour cap" do
    defp leg(secs), do: %{player: "P", secs_to_game: secs}

    test "no filter keeps everything" do
      legs = [leg(60), leg(500_000)]
      assert Filters.legs(legs, Filters.default()) == legs
    end

    test "a cap drops what is further out" do
      kept = Filters.legs([leg(3600), leg(4 * 3600)], %{to_game: 3})

      assert kept == [leg(3600)]
    end

    test "the boundary is inclusive" do
      assert Filters.legs([leg(3 * 3600)], %{to_game: 3}) == [leg(3 * 3600)]
    end

    # A MISSING TIMESTAMP IS NOT A DISTANT GAME. Dropping these would shrink
    # the pool for a reason that has nothing to do with the filter -- the
    # same rule Shortlist's own @max_days_ahead follows.
    test "a leg with no start time is kept" do
      assert Filters.legs([leg(nil), %{player: "Q"}], %{to_game: 3}) ==
               [leg(nil), %{player: "Q"}]
    end
  end

  describe "keep_play?/2 -- correlation" do
    defp play(boost), do: %{size: 2, correlation_boost: boost}

    test "no filter keeps both kinds" do
      assert Filters.keep_play?(play(1.0), Filters.default())
      assert Filters.keep_play?(play(1.19), Filters.default())
    end

    test "correlated only wants a measured pair" do
      f = %{correlation: :correlated}

      assert Filters.keep_play?(play(1.19), f)
      refute Filters.keep_play?(play(1.0), f)
    end

    test "independent only wants none" do
      f = %{correlation: :independent}

      assert Filters.keep_play?(play(1.0), f)
      refute Filters.keep_play?(play(1.19), f)
    end

    # A boost of exactly 1.0 is what Correlations returns when it found
    # nothing it could prove -- which is most entries. It is "independent",
    # not "correlated by zero".
    test "an entry with no boost recorded counts as independent" do
      assert Filters.keep_play?(%{size: 2}, %{correlation: :independent})
      refute Filters.keep_play?(%{size: 2}, %{correlation: :correlated})
    end
  end

  describe "describe/1" do
    test "names every active narrowing" do
      note = Filters.describe(%{to_game: 6, legs: 2, correlation: :correlated})

      assert note =~ "<= 6h to game"
      assert note =~ "2-leg only"
      assert note =~ "correlated only"
    end

    test "names only the ones that are on" do
      note = Filters.describe(%{to_game: :any, legs: 3, correlation: :any})

      assert note == "3-leg only"
    end
  end
end
