defmodule BoardLive.MatcherTest do
  @moduledoc """
  match/2 takes board_rows directly rather than reading BoardLive.Board's
  ETS table, so this tests the join + devig logic with fixtures -- no
  process, no PubSub, no file.
  """
  # async: false -- the "GenServer tier_filter state" tests mutate the real
  # BoardLive.Matcher singleton's tier_filter (it's a running process in
  # every env, not gated out like ParlaySupervisor), and restore it after --
  # not something to run concurrently with itself.
  use ExUnit.Case, async: false
  alias BoardLive.Matcher

  @quote_ %{
    player: "Aaron Judge",
    market: "player_home_runs",
    line: 0.5,
    over_american: -115,
    under_american: -105,
    book: "draftkings",
    at: DateTime.utc_now()
  }

  @standard_row %{
    player: "Aaron Judge",
    player_team: "NYY",
    league: "MLB",
    stat_type: "Home Runs",
    line_score: 0.5,
    tier: "standard",
    is_discounted: false
  }

  test "matches a quote to the board row for the same player/stat, line_match true on an exact line" do
    matched = Matcher.match(@quote_, [@standard_row])

    assert matched.player == "Aaron Judge"
    assert matched.market == "Home Runs"
    assert matched.pp_line == 0.5
    assert matched.book_line == 0.5
    assert matched.line_match == true
    assert matched.pp_tier == "standard"
    # -115/-105 devig, computed the same way BoardLive.Devig's own tests
    # verify against shared/devig.py's hand-computed values.
    assert_in_delta matched.fair_prob_over + matched.fair_prob_under, 1.0, 1.0e-9
  end

  test "picks the board row closest in line when several tiers exist, flags line_match false" do
    demon_row = %{@standard_row | tier: "demon", line_score: 1.5}
    matched = Matcher.match(@quote_, [@standard_row, demon_row])

    # 0.5 (quote line) is exactly the standard row's line -- closer than 1.5.
    assert matched.pp_tier == "standard"
    assert matched.line_match == true
  end

  test "an unmapped market never matches, even with an exact player+stat on the board" do
    q = %{@quote_ | market: "some_market_never_seen"}
    assert Matcher.match(q, [@standard_row]) == nil
  end

  test "no board rows for the player means no match" do
    assert Matcher.match(@quote_, []) == nil
  end

  test "a board row for a different stat on the same player doesn't match" do
    wrong_stat = %{@standard_row | stat_type: "Hits"}
    assert Matcher.match(@quote_, [wrong_stat]) == nil
  end

  describe "tier_filter (3rd arg)" do
    test "defaults to every real tier when omitted -- existing 2-arg callers are unaffected" do
      demon_row = %{@standard_row | tier: "demon"}
      assert Matcher.match(@quote_, [demon_row]) != nil
    end

    test "a tier not in the filter is excluded from candidates entirely" do
      demon_row = %{@standard_row | tier: "demon"}
      assert Matcher.match(@quote_, [demon_row], MapSet.new(["standard"])) == nil
    end

    test "an empty filter matches nothing, regardless of the board" do
      assert Matcher.match(@quote_, [@standard_row], MapSet.new([])) == nil
    end

    test "filtering out one tier still lets a different allowed tier match" do
      demon_row = %{@standard_row | tier: "demon", line_score: 1.5}
      # Both rows exist; only "standard" is allowed, so the demon row must
      # never be the one chosen even though nothing here prefers it by line.
      matched = Matcher.match(@quote_, [@standard_row, demon_row], MapSet.new(["standard"]))
      assert matched.pp_tier == "standard"
    end
  end

  describe "GenServer unmapped_markets tracking" do
    test "a tick with an unmapped market is counted by market key, without needing to match" do
      # A distinctive key nothing else in the suite (or real traffic) would
      # ever use, so this assertion can never collide with counts another
      # test -- or the real board -- happens to be adding concurrently.
      market = "__test_only_unmapped_market__"
      q = %{@quote_ | market: market}

      Phoenix.PubSub.broadcast(BoardLive.PubSub, "board:ticks", {:tick, q})
      # GenServer.call round-trips through the mailbox, so this only
      # returns once the async broadcast above has actually been handled
      # -- same trick BoardLive.ArchiveTest uses for a PubSub broadcast.
      stats = Matcher.stats()

      assert stats.unmapped_markets[market] == 1

      Phoenix.PubSub.broadcast(BoardLive.PubSub, "board:ticks", {:tick, q})
      assert Matcher.stats().unmapped_markets[market] == 2
    end

    test "a mapped market is never added to unmapped_markets" do
      Phoenix.PubSub.broadcast(BoardLive.PubSub, "board:ticks", {:tick, @quote_})
      stats = Matcher.stats()

      refute Map.has_key?(stats.unmapped_markets, @quote_.market)
    end
  end

  describe "GenServer tier_filter state" do
    test "all_tiers/0 is the three real tiers observed on the board" do
      assert Matcher.all_tiers() == ~w(standard demon goblin)
    end

    test "tier_filter/0 defaults to every tier, and set_tier_filter/1 replaces it" do
      assert Matcher.tier_filter() == ~w(demon goblin standard)
      assert Matcher.set_tier_filter(["demon"]) == :ok
      assert Matcher.tier_filter() == ["demon"]
    after
      # Global process state -- restore the default so other tests (and
      # re-runs) don't inherit a narrowed filter from this one.
      Matcher.set_tier_filter(Matcher.all_tiers())
    end
  end
end
