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

  describe "enabled?/1" do
    test "true for every sport when the supervisor isn't running at all -- nothing to defer to" do
      assert ParlaySupervisor.enabled?("baseball_mlb") == true
      assert ParlaySupervisor.enabled?("some_sport_never_configured") == true
    end

    @tag capture_log: true
    test "actually delegates to running?/1 once something is registered under the name, rather than always returning true" do
      # A real ParlaySupervisor can't be started here without a
      # PARLAY_API_KEY (each ParlaySocket child would fail init/1 and
      # crash-loop the supervisor) -- registering ANY process under the
      # name is enough to prove enabled?/1 takes the "supervisor is up"
      # branch instead of the "nothing running" shortcut: which_children
      # on a non-Supervisor process fails, running?/1's own :exit catch
      # turns that into `false`, and enabled?/1 must surface that `false`,
      # not silently fall back to `true`.
      # Agent.start/2, not start_link/2: a linked dummy process would take
      # THIS test process down with it when which_children crashes it
      # (Agent.Server has no clause for that call) -- the crash itself is
      # the point, so it must not be linked to the process observing it.
      {:ok, pid} = Agent.start(fn -> :ok end, name: BoardLive.ParlaySupervisor)

      # The dummy Agent doesn't survive the bad call that proves the point
      # (which_children crashes it -- that's the whole mechanism this test
      # relies on), so cleanup has to tolerate it already being gone.
      try do
        assert ParlaySupervisor.enabled?("baseball_mlb") == false
      after
        if Process.alive?(pid), do: Agent.stop(pid)
      end
    end
  end
end
