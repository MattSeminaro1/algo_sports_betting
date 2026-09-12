defmodule BoardLiveWeb.TopRecommendationsTest do
  @moduledoc """
  top_recommendations/2 is pure -- no LiveView, no PubSub -- tested directly.
  """
  use ExUnit.Case, async: true
  alias BoardLiveWeb.DashboardLive

  defp match_(overrides) do
    Map.merge(
      %{
        player: "Aaron Judge",
        sport: "baseball_mlb",
        market: "Home Runs",
        pp_tier: "standard",
        pp_line: 0.5,
        book_line: 0.5,
        book: "draftkings",
        fair_prob_over: 0.5,
        fair_prob_under: 0.5
      },
      overrides
    )
  end

  test "carries the tier through so Recommendations can show it" do
    [rec] = DashboardLive.top_recommendations([match_(%{pp_tier: "demon"})])
    assert rec.tier == "demon"
  end

  test "carries the sport and the book's own line through" do
    [rec] =
      DashboardLive.top_recommendations([
        match_(%{sport: "americanfootball_nfl", book_line: 24.5})
      ])

    assert rec.sport == "americanfootball_nfl"
    assert rec.book_line == 24.5
  end

  test "lists every distinct book that priced the leg, not just the newest match's book" do
    newest = match_(%{book: "fanduel", fair_prob_over: 0.6, fair_prob_under: 0.4})
    older_same_book = match_(%{book: "fanduel", fair_prob_over: 0.55, fair_prob_under: 0.45})
    different_book = match_(%{book: "draftkings", fair_prob_over: 0.58, fair_prob_under: 0.42})

    [rec] = DashboardLive.top_recommendations([newest, older_same_book, different_book])
    # newest supplies the displayed probability/edge...
    assert rec.prob == 0.6
    # ...but books lists every distinct book seen for this leg, deduped and sorted.
    assert rec.books == ["draftkings", "fanduel"]
  end

  test "ranks by distance from a coinflip, not raw probability" do
    small_edge = match_(%{player: "A", fair_prob_over: 0.55, fair_prob_under: 0.45})
    big_edge = match_(%{player: "B", fair_prob_over: 0.30, fair_prob_under: 0.70})

    [top, second] = DashboardLive.top_recommendations([small_edge, big_edge])
    # B's Under at 0.70 is a bigger coinflip-distance than A's Over at 0.55.
    assert top.player == "B"
    assert top.side == "Under"
    assert_in_delta top.edge, 0.20, 1.0e-9
    assert second.player == "A"
  end

  test "picks the side (Over/Under) with the higher fair probability" do
    [rec] =
      DashboardLive.top_recommendations([match_(%{fair_prob_over: 0.4, fair_prob_under: 0.6})])

    assert rec.side == "Under"
    assert rec.prob == 0.6
  end

  test "groups by player+market, using the first (most recent) occurrence for the displayed odds" do
    stale = match_(%{fair_prob_over: 0.9, fair_prob_under: 0.1})
    fresh = match_(%{fair_prob_over: 0.6, fair_prob_under: 0.4})

    # `fresh` first, since callers prepend the newest match (same convention
    # as the Live Board / Matched Props row lists).
    [rec] = DashboardLive.top_recommendations([fresh, stale])
    assert rec.prob == 0.6
  end

  test "respects the n limit" do
    matches = for i <- 1..15, do: match_(%{player: "P#{i}", fair_prob_over: 0.9})
    assert length(DashboardLive.top_recommendations(matches, 10)) == 10
  end

  test "an empty match list yields no recommendations" do
    assert DashboardLive.top_recommendations([]) == []
  end
end
