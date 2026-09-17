defmodule BoardLiveWeb.HealthController do
  @moduledoc """
  `/api/health` -- this app reporting on itself, for an outside judge.

  All the judgement lives in BoardLive.Health.snapshot/0, which the periodic
  dead-man pinger uses too. Deliberately not reimplemented here: two copies of
  "what counts as healthy" drift apart, and then the endpoint and the alert
  disagree about whether anything is wrong, which is worse than either being
  wrong on its own.

  It reports; it does not decide. Nothing here pushes an alert, because a
  process cannot report its own absence -- if this app is down then so is this
  endpoint, and the ABSENCE of a reply is the signal a caller should act on.
  """
  use BoardLiveWeb, :controller

  alias BoardLive.{Archive, Health}

  def index(conn, _params) do
    snap = Health.snapshot()

    body = %{
      status: to_string(snap.status),
      sports: snap.sports,
      sports_streaming: snap.sports_streaming,
      sports_total: snap.sports_total,
      stale_frame_ms: snap.stale_frame_ms,
      board: snap.board,
      archive_rows_this_run: archive_rows(),
      # So a reader can tell whether layer 4 is actually armed, without
      # guessing from the absence of alerts.
      deadman_configured: Health.deadman_url() != nil
    }

    # A status code a caller can judge on without parsing the body: anything
    # polling this should not need a JSON parser to answer "is it alive".
    conn
    |> put_status(if snap.status == :ok, do: 200, else: 503)
    |> json(body)
  end

  # Archive.stats/0 is a GenServer.call, so it can block if Archive is wedged --
  # which is one of the states this endpoint exists to reveal. A health check
  # that hangs reports nothing, so this fails fast and says nil rather than
  # taking the whole response down with it.
  defp archive_rows do
    Archive.stats().written
  catch
    :exit, _ -> nil
  end
end
