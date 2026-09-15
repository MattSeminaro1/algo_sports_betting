defmodule BoardLive.ParlaySupervisorTest do
  @moduledoc """
  BoardLive.ParlaySupervisor isn't started in the test env (config
  :board_live, :start_parlay_stream, false), which makes this the natural
  place to prove its control-panel functions degrade safely instead of
  crashing when there's no live-stream infrastructure at all -- exactly the
  state a machine with no PARLAY_API_KEY is in too.
  """
  # async: false -- one test registers a process under the real
  # BoardLive.ParlaySupervisor name, global state other test files don't
  # touch but that shouldn't run concurrently with itself.
  use ExUnit.Case, async: false
  alias BoardLive.ParlaySupervisor

  test "sports/0 doesn't need the supervisor running (it's just the fixed list)" do
    assert ParlaySupervisor.sports() ==
             ~w(baseball_mlb americanfootball_nfl americanfootball_ncaaf basketball_nba)
  end

  test "running?/1 is false, not a crash, when the supervisor isn't started" do
    assert ParlaySupervisor.running?("baseball_mlb") == false
  end

  test "stop_sport/1 and start_sport/1 don't crash when the supervisor isn't started" do
    assert ParlaySupervisor.stop_sport("baseball_mlb") == :ok
    assert ParlaySupervisor.start_sport("baseball_mlb") == :ok
  end
end
