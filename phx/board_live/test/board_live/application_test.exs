defmodule BoardLive.ApplicationTest do
  @moduledoc """
  The app must survive its upstream being gone.

  On 2026-09-15 ParlayAPI returned HTTP 530 to every sport at once. Each
  ParlaySocket died on an unhandled message, ParlaySupervisor exceeded the
  default 3-in-5s restart budget, the failure escalated here, and
  BoardLive.Supervisor -- also on the default -- shut the ENTIRE application
  down. Crash dump, ports closed, archive stopped, dashboard gone. None of
  the Endpoint, Relay, Archive or Board has anything to do with ParlayAPI
  being reachable, and all of them died anyway.

  Both levels were raised. This file guards the top one; the subtree's own
  budget is guarded in parlay_supervisor_test.exs. Guarding only the subtree
  was the original incomplete fix, and it is exactly the sort of thing that
  reads as done while leaving the escalation path intact.
  """
  use ExUnit.Case, async: true

  test "the top-level supervisor tolerates a subtree collapsing repeatedly" do
    # start/2 cannot be called here (the application is already running), so
    # the options are read from the same function start/2 passes to
    # Supervisor.start_link/2 -- no second copy, no :sys.get_state gymnastics.
    flags = BoardLive.Application.supervisor_opts()

    assert flags[:strategy] == :one_for_one
    # Comfortably more than one subtree collapse, so a bad upstream minute
    # cannot reach the Endpoint and the Archive.
    assert flags[:max_restarts] >= 10
    # ...but still bounded: a genuine boot fault (missing key, port already
    # held by a second copy) has to fail loudly instead of spinning.
    assert flags[:max_restarts] < 1000
    assert flags[:max_seconds] == 60
  end
end
