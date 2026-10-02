defmodule BoardLive.Recommendations.TierAmbiguityTest do
  @moduledoc """
  "Over 4.5 Receptions" is not an instruction when the app lists 4.5 twice.

  REPORTED 2026-10-01 as "why does Elixir keep telling me to bet the over on
  goblins". It was not recommending goblins -- the tier filter is standard-only
  and that was verified live. The push was SILENT about WHICH offer it meant.

  PrizePicks lists the same player, stat and LINE NUMBER as separate projections
  at different tiers. Justin Stevenson Receptions 4.5 existed twice that day:
  projection 15354938 `standard, under_or_over` and 15356323 `goblin, over`. The
  push printed "Over 4.5 Receptions", the app showed two entries at 4.5, and one
  of them wore a goblin icon. Measured on that board: 140 (player, stat, line)
  triples carried more than one tier, 71 of them a goblin beside the standard --
  nearly half the legs in a shortlist.

  Taking the goblin is strictly worse at IDENTICAL risk: the same number for a
  reduced payout. So the ambiguity cost money in the one direction the reader
  could not detect from the push.

  Hiding "standard" was deliberate and wrong for the reason it looked right: it
  IS the common case, and the one thing the reader needs is "take the plain one,
  not the goblin at the same number".
  """
  use ExUnit.Case, async: true

  alias BoardLive.Recommendations.Shortlist

  defp leg(over \\ %{}) do
    Map.merge(
      %{
        player: "Ambiguity Tester",
        team: "NYY",
        market: "Receptions",
        pp_line: 4.5,
        side: "Over",
        prob: 0.58,
        edge: 0.08,
        line_edge: 0.0,
        n_books: 5,
        confidence: "HIGH",
        rejected_books: [],
        tier: "standard",
        flash?: false,
        lineup: :confirmed
      },
      over
    )
  end

  defp body(legs) do
    %{
      plays: [
        %{ev: 0.12, size: length(legs), legs: legs, confidence: "MED",
          multiplier: 6.0, joint: 0.2, concentrated_players: []}
      ],
      positive_count: 1,
      single: nil
    }
    |> Shortlist.to_message()
    |> elem(1)
  end

  # A board row as BoardLive.Board.db_row_summary/1 shapes it.
  defp board_row(tier, line) do
    %{
      player: "Ambiguity Tester",
      player_team: "NYY",
      league: "NFL",
      stat_type: "Receptions",
      tier: tier,
      wager_sides: "under_or_over",
      line_score: line,
      base_line_score: line,
      is_discounted: false,
      flash?: false,
      start_time: nil,
      projection_id: "x#{tier}#{line}",
      player_id: "p1",
      board_source: "scrape"
    }
  end

  defp with_board(rows, fun) do
    key = BoardLive.Names.name_key("Ambiguity Tester")
    had = BoardLive.Board.rows_for(key)
    :ets.insert(BoardLive.Board, {key, rows})

    try do
      fun.()
    after
      if had == [], do: :ets.delete(BoardLive.Board, key),
        else: :ets.insert(BoardLive.Board, {key, had})
    end
  end

  # ------------------------------------------------- the ambiguous case

  test "a goblin at the same number is named, not merely hinted at" do
    with_board([board_row("standard", 4.5), board_row("goblin", 4.5)], fn ->
      out = body([leg()])

      assert out =~ "take the standard",
             "the push did not say which offer to take"
      assert out =~ "NOT the goblin",
             "the push did not name the one to avoid"
    end)
  end

  test "a demon at the same number is named too" do
    with_board([board_row("standard", 4.5), board_row("demon", 4.5)], fn ->
      assert body([leg()]) =~ "NOT the demon at this number"
    end)
  end

  test "both are named when both share the line" do
    rows = [board_row("standard", 4.5), board_row("demon", 4.5),
            board_row("goblin", 4.5)]

    with_board(rows, fn ->
      out = body([leg()])

      assert out =~ "demon/goblin", "only one of the two was named"
    end)
  end

  # ------------------------------------------------- the unambiguous case

  test "a standard leg with nothing to confuse it with stays quiet" do
    # The reason the tag was suppressed in the first place: nearly every leg is
    # standard, and tagging all of them would be noise that gets skimmed past.
    with_board([board_row("standard", 4.5), board_row("goblin", 3.5)], fn ->
      out = body([leg()])

      refute out =~ "NOT the",
             "a leg with no same-line sibling was tagged anyway"
      refute out =~ "standard", "the common case was labelled needlessly"
    end)
  end

  test "a different line at another tier does not count as a collision" do
    # 3.5 goblin alongside 4.5 standard is the NORMAL shape of the board -- tiers
    # are usually at different numbers, and that is not ambiguous at all.
    with_board([board_row("standard", 4.5), board_row("demon", 9.5)], fn ->
      refute body([leg()]) =~ "NOT the"
    end)
  end

  test "a non-standard leg still names its own tier when alone" do
    # Reachable when the tier filter is widened from the Control tab.
    with_board([board_row("demon", 4.5)], fn ->
      assert body([leg(%{tier: "demon"})]) =~ "demon"
    end)
  end

  # ------------------------------------------------- it must never crash

  test "an unknown player annotates nothing rather than raising" do
    out = body([leg(%{player: "Nobody On This Board"})])

    assert out =~ "Nobody On This Board"
  end

  test "a leg with no line is handled" do
    assert body([leg(%{pp_line: nil})]) =~ "Ambiguity Tester"
  end

  # ASCII ONLY. This string reaches an ntfy push and a Windows console, and a
  # single non-Latin-1 character in this path has twice killed a run with
  # UnicodeEncodeError AFTER it had already written the report ("Laura Juskaite",
  # 2026-08-25; a U+0117 name, 2026-09-20). An em dash here would be that bug
  # again, in a line added to prevent a different one.
  test "the annotation is pure ASCII" do
    with_board([board_row("standard", 4.5), board_row("goblin", 4.5)], fn ->
      out = body([leg()])

      for <<c <- out>>, do: assert(c < 128, "non-ASCII byte in the push body")
    end)
  end
end
