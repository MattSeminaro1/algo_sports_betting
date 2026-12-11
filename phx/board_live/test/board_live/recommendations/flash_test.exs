defmodule BoardLive.Recommendations.FlashTest do
  @moduledoc """
  Promo lines, which no book quotes and the matcher therefore never sees.

  Found by diffing the two pushes on one board: batch_pickem's top play was
  +53% EV and built on `Patrick Mahomes MORE 0.5 Pass Yards [FLASH]`. Elixir
  offered nothing like it, and could not have -- BoardLive.Matcher only emits
  a match when a BOOK quote arrives, and no sportsbook prices "pass yards
  0.5". The leg had no route into the pool at all.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Recommendations.Flash

  defp row(over \\ %{}) do
    Map.merge(
      %{
        player: "Patrick Mahomes",
        player_team: "KC",
        league: "NFL",
        stat_type: "Pass Yards",
        tier: "standard",
        # effective_line/1 already resolved the discount, so line_score IS the
        # number you would bet and base_line_score is what it came down from.
        line_score: 0.5,
        base_line_score: 221.5,
        flash?: true,
        projection_id: "15043434",
        start_time: DateTime.utc_now() |> DateTime.add(7200) |> DateTime.to_iso8601()
      },
      over
    )
  end

  test "a flash row becomes a leg the ranking can use" do
    [leg] = Flash.legs([row()])

    assert leg.player == "Patrick Mahomes"
    assert leg.pp_line == 0.5, "the DISCOUNTED number is the one you bet"
    assert leg.flash?
    assert leg.market == "Pass Yards"
  end

  # A promo is listed over-only (wager_sides = 'over'), and the discount
  # exists to make the over easy. An under on a deliberately generous number
  # is the wrong side of it.
  test "a flash leg is always the Over" do
    [leg] = Flash.legs([row()])
    assert leg.side == "Over"
  end

  # 0.75 is batch_pickem/daily.py's FLASH_DEFAULT_PROB. The two runtimes
  # cannot import each other, so drift shows up only here.
  test "priced at the batch's own flash assumption" do
    [leg] = Flash.legs([row()])

    assert Flash.default_prob() == 0.75
    assert leg.prob == 0.75
  end

  # A GUESS IS NOT A MEASUREMENT, however conservative. Mahomes clears 0.5
  # passing yards essentially always, so 0.75 understates it -- which is the
  # safe direction to be wrong about a bet, but still not evidence.
  test "a flash leg is LOW confidence and claims no books" do
    [leg] = Flash.legs([row()])

    assert leg.confidence == "LOW"
    assert leg.n_books == 0
    assert leg.dispersion == nil
  end

  test "the discount is carried as line_edge, so displacement still ranks" do
    [leg] = Flash.legs([row()])

    # 221.5 -> 0.5 is essentially the whole line.
    assert leg.line_edge > 0.99
  end

  test "a non-flash row is ignored" do
    assert Flash.legs([row(%{flash?: false})]) == []
  end

  # The same rule every other leg obeys: an entry cannot be placed once the
  # game starts.
  test "a flash whose game has started is not offered" do
    started =
      row(%{start_time: DateTime.utc_now() |> DateTime.add(-60) |> DateTime.to_iso8601()})

    assert Flash.legs([started]) == []
  end

  # An unparseable or missing start time reads as UNKNOWN, never as started --
  # dropping legs over a gap in the data would shrink the pool for a reason
  # unrelated to whether the game has begun.
  test "a flash with no usable start time is still offered" do
    assert [_] = Flash.legs([row(%{start_time: nil})])
    assert [_] = Flash.legs([row(%{start_time: "not a timestamp"})])
  end

  test "a row with no line is skipped rather than crashing" do
    assert Flash.legs([row(%{line_score: nil})]) == []
  end
end
