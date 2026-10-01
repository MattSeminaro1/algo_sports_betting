defmodule BoardLive.TakeableSideTest do
  @moduledoc """
  A recommendation you cannot place is worth less than no recommendation.

  REPORTED 2026-09-30 as "it told me to bet the under on a demon, which is
  obvious and not valid". It was not a ranking quirk. The two halves compounded:

    * `Matcher.put_pp_view` takes the UNDER whenever PrizePicks' line sits above
      the book's, because that is where the value is.
    * A DEMON line is set above the true line BY DESIGN. So the under is always
      the value side on a demon, its displacement is the largest on the board so
      it ranks top -- and PrizePicks offers ONLY THE OVER on 16,111 of its 21,267
      demon rows.

  So the logic that found an edge was the logic that found unplaceable bets, and
  it promoted them to the top. The same shape as `max_by(line_edge)` maximising
  reported edge by selecting the worst-quality book.

  `wager_sides` was in board.db the whole time and `BoardLive.Board` simply did
  not SELECT it.

  THE TIER FILTER DOES NOT COVER THIS, which is why these tests exist separately:
  1,061 STANDARD rows are over-only, and a line can be re-tiered AFTER it was
  matched.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Matcher

  defp match(side), do: %{pp_side: side, player: "A Player"}

  # ------------------------------------------------- the side must be offered

  test "an Under on an over-only row is refused" do
    # THE REPORTED BUG, as a test. A demon is over-only and the matcher wants the
    # under, so this is the exact combination that reached the push.
    assert Matcher.reject_untakeable_side(match("Under"), %{wager_sides: "over"}) ==
             nil
  end

  test "an Over on an under-only row is refused" do
    assert Matcher.reject_untakeable_side(match("Over"), %{wager_sides: "under"}) ==
             nil
  end

  test "the side that IS offered survives" do
    m = match("Over")

    assert Matcher.reject_untakeable_side(m, %{wager_sides: "over"}) == m
  end

  test "a two-sided row takes either side" do
    for side <- ~w(Over Under) do
      m = match(side)
      assert Matcher.reject_untakeable_side(m, %{wager_sides: "under_or_over"}) == m
    end
  end

  # THE SIDE IS REFUSED, NOT FLIPPED, and that is a decision rather than an
  # omission. If the under is the value side then the over is a bet the model
  # believes is bad, so offering it instead would recommend a negative-EV leg to
  # avoid an empty slot.
  test "a refused match is dropped rather than switched to the other side" do
    assert Matcher.reject_untakeable_side(match("Under"), %{wager_sides: "over"}) ==
             nil
  end

  # ------------------------------------------------- a missing field is kept

  test "an uncaptured wager_sides is kept rather than dropped" do
    # 1,873 standard rows have it NULL: the field is absent from some capture
    # paths, not false. Dropping those would discard a third of the standard
    # board to avoid an error nobody has observed there.
    for takeable <- [nil, ""] do
      m = match("Under")
      assert Matcher.reject_untakeable_side(m, %{wager_sides: takeable}) == m
    end
  end

  test "a row with no wager_sides key at all is kept" do
    m = match("Under")

    assert Matcher.reject_untakeable_side(m, %{}) == m
  end

  test "a nil match stays nil" do
    # put_pp_view can hand back the match unchanged, and match/3's `with` can
    # produce nil before this runs. It must compose either way.
    assert Matcher.reject_untakeable_side(nil, %{wager_sides: "over"}) == nil
  end

  # -------------------------------------------- the field reaches the matcher

  test "the board summary carries wager_sides" do
    # The bug was ONE MISSING COLUMN. This asserts the plumbing, so a future
    # edit to the SELECT list cannot quietly reopen it.
    rows =
      BoardLive.Board.index_db_rows([
        %{
          player: "A Player",
          team: "NYY",
          league: "MLB",
          stat: "Hits",
          stat_key: "hits",
          line: 1.5,
          tier: "standard",
          wager_sides: "over",
          is_promo: 0,
          flash_line: nil,
          status: "pre_game",
          start_time: nil,
          projection_id: "1",
          player_id: "p1",
          source: "scrape"
        }
      ])

    [row] = rows |> Enum.flat_map(fn {_k, v} -> v end)

    assert row.wager_sides == "over"
  end

  test "the board SELECT asks for wager_sides" do
    # Belt to the braces above: index_db_rows works on whatever map it is given,
    # so a correct summary says nothing about whether the query fetched the
    # column. That is exactly how this bug survived -- board.db had it all along.
    src = File.read!("lib/board_live/matching/board.ex")

    assert src =~ "wager_sides"

    assert Regex.match?(~r/SELECT[^"]*wager_sides[^"]*FROM board/s, src),
           "the board query does not select wager_sides"
  end

  # ------------------------------------------- match/3 END TO END, not by grep
  #
  # The first version of this test grepped the source for
  # "reject_untakeable_side" and PASSED with the call deleted -- the function was
  # still defined, just never reached. A test that cannot tell a defined function
  # from a called one is decorative, and this file exists because a decorative
  # check let unplaceable bets reach a push.

  defp board_row(sides, line_score) do
    %{
      player: "Test Skater",
      player_team: "LAK",
      league: "NHL",
      stat_type: "Shots On Goal",
      tier: "standard",
      wager_sides: sides,
      line_score: line_score,
      base_line_score: line_score,
      is_discounted: false,
      flash?: false,
      start_time: nil,
      projection_id: "99",
      player_id: "p99",
      board_source: "scrape"
    }
  end

  # pp_line ABOVE book_line is what makes put_pp_view choose the Under -- the
  # exact configuration a demon creates, and the one that produced the report.
  defp under_quote do
    %{
      player: "Test Skater",
      sport: "icehockey_nhl",
      market: "player_shots_on_goal",
      line: 1.5,
      over_american: -110,
      under_american: -110,
      book: "testbook"
    }
  end

  test "match/3 drops an Under it cannot place" do
    rows = [board_row("over", 2.5)]

    assert Matcher.match(under_quote(), rows, MapSet.new(["standard"])) == nil,
           "an over-only row was matched on the Under side"
  end

  test "match/3 keeps the same row when both sides are offered" do
    # The control: identical quote and line, only `wager_sides` differs. If this
    # fails the check is rejecting everything rather than the untakeable side.
    rows = [board_row("under_or_over", 2.5)]

    m = Matcher.match(under_quote(), rows, MapSet.new(["standard"]))

    assert m, "a two-sided row was dropped"
    assert m.pp_side == "Under", "the value side was not the under after all"
  end

  test "match/3 keeps an over-only row when the Over is the value side" do
    # pp_line BELOW book_line makes the Over the value side, which an over-only
    # row can take. Proves the check reads the side rather than the tier.
    rows = [board_row("over", 0.5)]

    m = Matcher.match(under_quote(), rows, MapSet.new(["standard"]))

    assert m && m.pp_side == "Over"
  end
end
