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
             ~w(baseball_mlb americanfootball_nfl americanfootball_ncaaf basketball_nba basketball_wnba)
  end

  test "running?/1 is false, not a crash, when the supervisor isn't started" do
    assert ParlaySupervisor.running?("baseball_mlb") == false
  end

  test "stop_sport/1 and start_sport/1 don't crash when the supervisor isn't started" do
    assert ParlaySupervisor.stop_sport("baseball_mlb") == :ok
    assert ParlaySupervisor.start_sport("baseball_mlb") == :ok
  end

  # These children are not independent: same host, same key, one upstream. So
  # the interesting number is not "can one socket flap" but "can all of them
  # die in the same second without the supervisor giving up" -- which is
  # precisely what ParlayAPI's HTTP 530 caused on 2026-09-15. The default
  # 3-in-5s was exceeded by the first round of crashes, this supervisor gave
  # up, the escalation reached BoardLive.Supervisor, and the whole application
  # shut down during someone else's outage.
  #
  # Asserted as a MULTIPLE of the sport count, not a magic number: the
  # moduledoc invites extending @sports to ~40, and a flat budget would
  # quietly get more dangerous with every sport added.
  test "restart intensity tolerates EVERY sport failing at once" do
    {:ok, {flags, children}} = ParlaySupervisor.init(:ok)
    n = length(ParlaySupervisor.sports())

    assert length(children) == n
    # At least one full round of every-sport-dies, with room to retry.
    assert flags.intensity >= n * 2
    assert flags.intensity == n * 3
    # Over a window long enough that a slow cascade still counts as one
    # incident rather than resetting between sports.
    assert flags.period == 60
  end
end
