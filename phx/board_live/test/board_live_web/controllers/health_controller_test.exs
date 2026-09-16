defmodule BoardLiveWeb.HealthControllerTest do
  @moduledoc """
  The endpoint an outside judge polls to learn whether the feed is alive.

  The point of it is the two-hour hole it closes. Before this, "is the feed
  working?" could only be answered by stat'ing the archive file, and matched
  rows are slate-driven -- so the check had to allow two hours of silence
  before calling anything wrong. Frame age is heartbeat-driven and needs no
  such grace.
  """
  use BoardLiveWeb.ConnCase, async: true

  # The test environment sets start_parlay_stream: false, so no sockets are
  # running here. That is the more interesting case anyway: this asserts the
  # endpoint reports a DEAD feed correctly and does not crash looking for
  # processes that do not exist -- a health check that 500s when things are
  # broken tells you nothing at the exact moment you need it.
  test "reports every sport as not streaming when no sockets run", %{conn: conn} do
    conn = get(conn, ~p"/api/health")

    # 503, not 200: something polling this must be able to judge on the status
    # code alone, without parsing the body.
    assert conn.status == 503
    body = json_response(conn, 503)

    assert body["status"] == "stalled"
    assert body["sports_streaming"] == 0
    assert body["sports_total"] == length(BoardLive.ParlaySupervisor.sports())

    for sport <- body["sports"] do
      assert sport["streaming?"] == false
      assert sport["last_frame_age_ms"] == nil
    end
  end

  test "names every configured sport, so a missing socket cannot hide", %{conn: conn} do
    body = conn |> get(~p"/api/health") |> json_response(503)
    reported = Enum.map(body["sports"], & &1["sport"])

    assert Enum.sort(reported) == Enum.sort(BoardLive.ParlaySupervisor.sports())
  end

  # The threshold is published in the response on purpose: the Python side
  # judges against it, and two copies of a number that must agree is how they
  # drift apart.
  test "publishes the staleness threshold it judged against", %{conn: conn} do
    body = conn |> get(~p"/api/health") |> json_response(503)

    # Past @silence_timeout_ms (75s), so any socket this stale has already
    # failed to force its own reconnect.
    assert body["stale_frame_ms"] > 75_000
  end
end
