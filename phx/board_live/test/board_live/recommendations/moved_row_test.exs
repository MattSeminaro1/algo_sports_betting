defmodule BoardLive.Recommendations.MovedRowTest do
  @moduledoc """
  A match is a snapshot; the pool it sits in is not.

  REPORTED THREE TIMES -- "it told me to bet the under on a demon", "it keeps
  telling me to bet the over on goblins", and then "still giving my demons and
  goblins to bet the opposite way, I have asked this one million times". The
  first two fixes could not have worked, because both acted at match time and
  the fault appears AFTER the match.

  BoardLive.Recommendations.Universe accumulates matches (5,969 of them on the
  live node, 2026-10-02). PrizePicks moves rows between tiers through the day --
  that is what a demon is, a line moved against you. The pool kept the snapshot
  taken while the row was standard, and the shortlist ranked it hours later with
  the side that was legal then:

      Universe:    Hampus Lindholm Points 0.5  tier "standard"  at 22:06:03Z
      live board:  Hampus Lindholm Points 0.5  tier "demon", wager_sides "over"
      pushed:      UNDER 0.5 Points

  Measured the same shape for Kyle Connor Points 0.5 (now goblin/over, pushed
  Over) and Kalif Raymond Receptions 3.5 (now demon). For all three NO standard
  row remains at that number, so Matcher.match/3 would refuse them outright
  today; the leg only survives because it was legal when it was built.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Recommendations.Shortlist

  @player "Moved Row Tester"
  @tiers MapSet.new(["standard"])

  defp leg(over \\ %{}) do
    Map.merge(
      %{
        player: @player,
        team: "NYR",
        market: "Points",
        pp_line: 0.5,
        side: "Under",
        prob: 0.58,
        edge: 0.08,
        n_books: 5,
        confidence: "HIGH",
        tier: "standard",
        flash?: false,
        lineup: :confirmed
      },
      over
    )
  end

  defp board_row(over \\ %{}) do
    Map.merge(
      %{
        player: @player,
        player_team: "NYR",
        league: "NHL",
        stat_type: "Points",
        tier: "standard",
        wager_sides: "under_or_over",
        line_score: 0.5,
        base_line_score: 0.5,
        is_discounted: false,
        flash?: false,
        start_time: nil,
        projection_id: "p1",
        player_id: "pl1",
        board_source: "scrape"
      },
      over
    )
  end

  defp with_board(rows, fun) do
    key = BoardLive.Names.name_key(@player)
    had = BoardLive.Board.rows_for(key)
    :ets.insert(BoardLive.Board, {key, rows})

    try do
      fun.()
    after
      if had == [],
        do: :ets.delete(BoardLive.Board, key),
        else: :ets.insert(BoardLive.Board, {key, had})
    end
  end

  # ------------------------------------------------- the reported failures

  test "a leg whose row has become a demon is dropped" do
    # THE EXACT CASE. Matched as standard, now demon and over-only, pushed Under.
    with_board([board_row(%{tier: "demon", wager_sides: "over"})], fn ->
      assert Shortlist.reject_moved_rows([leg()], @tiers) == [],
             "an Under was recommended on a demon PrizePicks lists over-only"
    end)
  end

  test "a leg whose row has become a goblin is dropped" do
    with_board([board_row(%{tier: "goblin", wager_sides: "over"})], fn ->
      assert Shortlist.reject_moved_rows([leg(%{side: "Over"})], @tiers) == []
    end)
  end

  test "a demon is dropped even when it would take either side" do
    # Kalif Raymond Receptions 3.5 was demon/under_or_over. The side is takeable,
    # so the match-time guard keeps it -- but a demon is still not what the
    # standard-only filter asked for, and the payout is not the one priced.
    with_board([board_row(%{tier: "demon", wager_sides: "under_or_over"})], fn ->
      assert Shortlist.reject_moved_rows([leg()], @tiers) == []
    end)
  end

  test "a row that has vanished from that number entirely is dropped" do
    with_board([board_row(%{line_score: 2.5})], fn ->
      assert Shortlist.reject_moved_rows([leg()], @tiers) == []
    end)
  end

  # ------------------------------------------------- what must still get through

  test "a leg whose row is unchanged survives" do
    with_board([board_row()], fn ->
      assert Shortlist.reject_moved_rows([leg()], @tiers) == [leg()]
    end)
  end

  test "a NULL wager_sides is kept, because absent is not no" do
    # 1,873 standard rows carry a NULL here. Treating that as a refusal would
    # throw away real bets -- the same call Matcher.reject_untakeable_side makes.
    with_board([board_row(%{wager_sides: nil})], fn ->
      assert Shortlist.reject_moved_rows([leg()], @tiers) == [leg()]
    end)
  end

  test "a widened tier filter still gets its demons" do
    # Demon and goblin are selectable from the Control tab. This check must not
    # veto a choice made there, so it reads the live filter rather than the
    # compiled-in default.
    widened = MapSet.new(["standard", "demon"])

    with_board([board_row(%{tier: "demon", wager_sides: "under_or_over"})], fn ->
      assert Shortlist.reject_moved_rows([leg()], widened) == [leg()]
    end)
  end

  test "a flash leg is exempt" do
    # A promo is over-only by construction and Flash builds it from the row that
    # is on the board right now, so there is no staleness to check.
    with_board([board_row(%{tier: "demon", wager_sides: "over"})], fn ->
      flash = leg(%{flash?: true, side: "Over"})
      assert Shortlist.reject_moved_rows([flash], @tiers) == [flash]
    end)
  end

  # ------------------------------------------------- it must never empty the push

  test "an unknown player is kept rather than silently dropped" do
    # THE FAILURE THIS MUST NOT CAUSE. The Board is ETS owned by another process:
    # mid-reload, before the first scrape, or in a test that never started it,
    # every lookup is empty. Dropping on that would empty every push forever and
    # look exactly like a quiet board.
    kept = leg(%{player: "Nobody On This Board"})

    assert Shortlist.reject_moved_rows([kept], @tiers) == [kept]
  end

  test "a leg with no line is kept" do
    with_board([board_row()], fn ->
      kept = leg(%{pp_line: nil})
      assert Shortlist.reject_moved_rows([kept], @tiers) == [kept]
    end)
  end

  # ------------------------------------------------- the Recommendations tab

  # The tab ranks raw matches, which say pp_side / pp_flash where a leg says
  # side / flash?. George Kittle Receptions 5.5, 2026-10-15: standard last seen
  # 20:25, demon at the same number 21:04, still the tab's top pick.
  defp match(over \\ %{}) do
    Map.merge(
      %{
        player: @player,
        market: "Points",
        pp_line: 0.5,
        pp_tier: "standard",
        pp_side: "Under",
        fair_prob_over: 0.42,
        fair_prob_under: 0.58,
        book: "draftkings"
      },
      over
    )
  end

  describe "reject_moved_matches/2" do
    test "drops a match whose row is now a demon" do
      with_board([board_row(%{tier: "demon", wager_sides: "over"})], fn ->
        assert Shortlist.reject_moved_matches([match()], @tiers) == []
      end)
    end

    test "drops a match whose number has left the board" do
      with_board([board_row(%{line_score: 1.5})], fn ->
        assert Shortlist.reject_moved_matches([match()], @tiers) == []
      end)
    end

    test "keeps a match whose row is still standard" do
      with_board([board_row()], fn ->
        assert Shortlist.reject_moved_matches([match()], @tiers) == [match()]
      end)
    end

    test "checks the side top_recommendations would show when pp_side is absent" do
      # fair under 0.58 -> shown as Under; an over-only row refuses it.
      m = Map.delete(match(), :pp_side)

      with_board([board_row(%{wager_sides: "over"})], fn ->
        assert Shortlist.reject_moved_matches([m], @tiers) == []
      end)
    end

    test "a flash match is exempt, as a flash leg is" do
      m = match(%{pp_flash: true, pp_side: "Over"})

      with_board([board_row(%{tier: "demon", wager_sides: "over"})], fn ->
        assert Shortlist.reject_moved_matches([m], @tiers) == [m]
      end)
    end

    test "an unknown player is kept" do
      m = match(%{player: "Nobody On This Board"})
      assert Shortlist.reject_moved_matches([m], @tiers) == [m]
    end
  end
end
