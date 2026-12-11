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
    test "defaults to STANDARD ONLY when omitted -- demon and goblin are opt-in" do
      # Changed 2026-09-16: the default was every tier. A caller that passes no
      # filter now gets what the running Matcher actually does, rather than a
      # more permissive answer only this function would ever give.
      demon_row = %{@standard_row | tier: "demon"}
      goblin_row = %{@standard_row | tier: "goblin"}

      assert Matcher.match(@quote_, [demon_row]) == nil
      assert Matcher.match(@quote_, [goblin_row]) == nil
      assert Matcher.match(@quote_, [@standard_row]) != nil
    end

    test "demon and goblin still match when explicitly asked for" do
      # Off by default is not the same as removed -- the control panel still
      # offers them and they must work when selected.
      demon_row = %{@standard_row | tier: "demon"}
      assert Matcher.match(@quote_, [demon_row], MapSet.new(["demon"])) != nil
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

    test "tier_filter/0 defaults to standard only, and set_tier_filter/1 replaces it" do
      # Changed 2026-09-16: demon and goblin are opt-in. They are still in
      # all_tiers/0 and still selectable -- just not on unless chosen.
      assert Matcher.tier_filter() == ~w(standard)
      assert Matcher.set_tier_filter(["demon"]) == :ok
      assert Matcher.tier_filter() == ["demon"]
    after
      # Global process state -- restore the DEFAULT (not every tier) so other
      # tests and re-runs inherit what the system actually starts with.
      Matcher.set_tier_filter(Matcher.default_tiers())
    end
  end

  describe "the PrizePicks line's own view" do
    # THE BUG THIS EXISTS FOR. Enum.min_by pairs a quote with the CLOSEST
    # PrizePicks line, and 45.5% of real matches are at a different number
    # (measured 2026-09-17 over 249,559 matches; the tail reached 180 yards --
    # a book quoting 300.5 Pass Yards paired with a PrizePicks line of 120.5).
    # The match carried the BOOK's probability and nothing said so, so the UI
    # showed "Over, 58%" against a line the 58% was never about.
    test "a softer PrizePicks line favours Over, with the book's prob as a FLOOR" do
      row = %{@standard_row | line_score: 20.0}
      # Book: 40 is a near coinflip. PrizePicks offers 20.
      q = %{@quote_ | line: 40.0, over_american: -105, under_american: -115}

      m = Matcher.match(q, [row])

      assert m.pp_side == "Over"
      # Guaranteed by monotonicity: clearing 20 is at least as likely as 40.
      assert m.pp_prob_floor == m.fair_prob_over
      assert m.line_edge > 0, "a softer line should register as an opportunity"
      refute m.line_match
    end

    test "a harder PrizePicks line favours Under, by the same argument" do
      row = %{@standard_row | line_score: 60.0}
      q = %{@quote_ | line: 40.0, over_american: -105, under_american: -115}

      m = Matcher.match(q, [row])

      assert m.pp_side == "Under"
      assert m.pp_prob_floor == m.fair_prob_under
      assert m.line_edge > 0
    end

    test "an exact line match keeps the higher-probability side and no displacement" do
      q = %{@quote_ | line: @standard_row.line_score}
      m = Matcher.match(q, [@standard_row])

      assert m.line_match
      assert m.line_edge == 0.0
      expected = if m.fair_prob_over >= m.fair_prob_under, do: "Over", else: "Under"
      assert m.pp_side == expected
    end

    # Relative, because raw units do not compare across markets: 1.0 off a hits
    # line is enormous and 1.0 off a passing-yards line is nothing.
    test "displacement is relative to the book line, not absolute" do
      near = Matcher.match(%{@quote_ | line: 40.0}, [%{@standard_row | line_score: 39.0}])
      far = Matcher.match(%{@quote_ | line: 4.0}, [%{@standard_row | line_score: 3.0}])

      assert far.line_edge > near.line_edge,
             "1.0 off a line of 4 must rank above 1.0 off a line of 40"
    end

    test "a zero book line cannot divide by zero" do
      m = Matcher.match(%{@quote_ | line: 0.0}, [%{@standard_row | line_score: 2.0}])
      assert m.line_edge == 0.0
    end
  end

  describe "time to game, for the backtest" do
    # WRITTEN INTO EVERY ARCHIVED MATCH so the data lake can answer "how do
    # lines move as game time approaches" on its own. Without it that question
    # needs a join to the games table, which only covers MLB -- so for NFL, CFB
    # and everything else it was unanswerable.
    test "counts down to kickoff" do
      start = DateTime.utc_now() |> DateTime.add(3600, :second) |> DateTime.to_iso8601()
      m = Matcher.match(@quote_, [Map.put(@standard_row, :start_time, start)])

      assert m.secs_to_game > 3500 and m.secs_to_game <= 3600
    end

    test "goes negative once the game is underway" do
      start = DateTime.utc_now() |> DateTime.add(-1800, :second) |> DateTime.to_iso8601()
      m = Matcher.match(@quote_, [Map.put(@standard_row, :start_time, start)])

      assert m.secs_to_game < 0, "a started game should read as negative, not zero"
    end

    # nil rather than a guess: a wrong countdown would quietly corrupt the very
    # backtest this exists to enable, and "unknown" is usable where "0" is not.
    test "unknown rather than zero when the timestamp is missing or junk" do
      assert Matcher.match(@quote_, [@standard_row]).secs_to_game == nil

      junk = Map.put(@standard_row, :start_time, "not a timestamp")
      assert Matcher.match(@quote_, [junk]).secs_to_game == nil
    end
  end

  describe "join keys, so the archive can reach the result" do
    # WITHOUT THESE THE ARCHIVE ANSWERS HALF A QUESTION. Every match recorded
    # how the lines moved and carried no way to reach what HAPPENED -- joining
    # movement to a result meant matching on player name and market string,
    # the fuzzy comparison shared/identity.py exists to make unnecessary.
    #
    # projection_id is PrizePicks' own key and is on 100% of graded_legs, so
    # this turns that into one exact join.
    test "a match carries projection_id, player_id and stat_key" do
      row =
        @standard_row
        |> Map.put(:projection_id, "14690451")
        |> Map.put(:player_id, "mlb:test_player")
        |> Map.put(:stat_key, "hits")

      m = Matcher.match(@quote_, [row])

      assert m.projection_id == "14690451"
      assert m.player_id == "mlb:test_player"
      assert m.stat_key == "hits"
    end

    # nil rather than absent: a board row predating identity resolution still
    # produces a usable match, it simply cannot be joined to a result. Dropping
    # the match entirely would lose the line movement too.
    test "a row without ids still matches, with the keys nil" do
      m = Matcher.match(@quote_, [@standard_row])

      assert m.projection_id == nil
      assert m.pp_line == @standard_row.line_score, "the match itself still works"
    end

    # fair_prob_over is devig(over_american, under_american). Keeping only the
    # result and discarding the inputs makes every question about HOW it was
    # derived unanswerable later -- what vig the book charged, whether a
    # different devig method agrees, whether an odd probability came from an
    # odd price. Two integers a row.
    test "a match carries the American prices its probability was devigged from" do
      m = Matcher.match(@quote_, [@standard_row])

      assert m.over_american == @quote_.over_american
      assert m.under_american == @quote_.under_american
      refute is_nil(m.fair_prob_over), "the derived number is still there too"
    end

    # Whether a line was seen by the 17:00 sweep or only while the extension
    # was watching changes what its ABSENCE means later.
    test "a match carries which board source the line came from" do
      row = Map.put(@standard_row, :board_source, "scrape")

      assert Matcher.match(@quote_, [row]).board_source == "scrape"
      assert Matcher.match(@quote_, [@standard_row]).board_source == nil
    end
  end
end
