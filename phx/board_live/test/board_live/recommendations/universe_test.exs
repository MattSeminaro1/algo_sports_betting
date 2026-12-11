defmodule BoardLive.Recommendations.UniverseTest do
  # The pool is a process-wide singleton fed by PubSub: see Universe.reset/0.
  use ExUnit.Case, async: false

  alias BoardLive.Recommendations.Universe

  setup do
    Universe.reset()
    on_exit(&Universe.reset/0)
  end

  defp match(over) do
    Map.merge(
      %{
        player: "Cooper Kupp", player_team: "SEA", sport: "americanfootball_nfl",
        league: "NFL", market: "Receiving Yards", pp_line: 22.5, pp_side: "Over",
        pp_tier: "standard", book: "novig", fair_prob_over: 0.5,
        fair_prob_under: 0.5, pp_prob_floor: 0.5, line_edge: 0.0,
        board_source: "parlayapi", secs_to_game: 3600, at: DateTime.utc_now()
      },
      over
    )
  end

  defp players, do: Universe.all() |> Enum.map(& &1.player) |> Enum.sort()

  # 2026-10-15, Seahawks-Broncos: novig's in-game alternates priced against
  # PrizePicks' pregame 22.5 filled the tab's top 10.
  test "a parlayapi row is dropped at kickoff, not thirty minutes after" do
    Universe.put(match(%{secs_to_game: -60}))
    assert players() == []
  end

  test "a scraped or extension row keeps the thirty minutes" do
    Universe.put(match(%{board_source: "live", secs_to_game: -60}))
    Universe.put(match(%{player: "Gone", board_source: "live", secs_to_game: -31 * 60}))
    assert players() == ["Cooper Kupp"]
  end

  test "the in-game quote also removes the prop's pregame entry for that book" do
    Universe.put(match(%{secs_to_game: 600}))
    assert players() == ["Cooper Kupp"]
    Universe.put(match(%{secs_to_game: -5}))
    assert players() == []
  end

  test "time to game is counted from now, not from when the quote arrived" do
    # Matched ten minutes before kickoff, read twelve minutes later: started.
    twelve_min_ago = DateTime.add(DateTime.utc_now(), -12 * 60, :second)
    Universe.put(match(%{secs_to_game: 600, at: twelve_min_ago}))
    assert players() == []

    fresh = DateTime.add(DateTime.utc_now(), -60, :second)
    Universe.put(match(%{player: "Later", secs_to_game: 7200, at: fresh}))
    [m] = Universe.all()
    assert m.secs_to_game in 7138..7141
  end

  test "the prune sweeps what started since it was put" do
    two_min_ago = DateTime.add(DateTime.utc_now(), -120, :second)
    Universe.put(match(%{secs_to_game: 60, at: two_min_ago}))
    assert Universe.prune() == 1
  end

  test "no start time is a data gap, not a started game" do
    Universe.put(match(%{secs_to_game: nil}))
    assert players() == ["Cooper Kupp"]
  end
end
