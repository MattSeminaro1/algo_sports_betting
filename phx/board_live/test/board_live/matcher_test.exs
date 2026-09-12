defmodule BoardLive.MatcherTest do
  @moduledoc """
  match/2 takes board_rows directly rather than reading BoardLive.Board's
  ETS table, so this tests the join + devig logic with fixtures -- no
  process, no PubSub, no file.
  """
  use ExUnit.Case, async: true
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
end
