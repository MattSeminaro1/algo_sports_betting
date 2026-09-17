defmodule BoardLive.Relay.PushFrame do
  @moduledoc """
  Reads PrizePicks' websocket pushes into line changes.

  The site's board is kept current by two different mechanisms, and only one of
  them was ever wired up here:

    * `GET /projections` returns the full DESCRIPTIVE catalogue -- player, team,
      league, stat, line -- but only for the league the page happens to be
      showing. That is what BoardLive.Relay.BoardProjections parses, and why a
      single open tab only ever refreshed one league of thirty-six.

    * `wss://ws.prizepicks.com/connection/websocket` (Centrifugo) pushes
      DELTAS, on two global channels -- `projection` and `game`. Not
      `projection:NFL`: measured 2026-09-16, one session pushed 9,606 distinct
      projection ids spanning fourteen leagues while the tab sat on NFL.

  So the stream was never the thing limiting coverage. It carries the whole
  board; nothing was reading it. Every one of those pushes was captured to disk
  and dropped.

  A delta looks like this, and what it LACKS is the important part:

      {"push":{"channel":"projection","pub":{"data":{"value":
        {"id":"14832182","line_score":1.5,"odds_type":"demon",
         "status":"pre_game","is_live":false,"start_time":"...",
         "updated_at":"..."}}}}}

  No player, no team, no league, no stat. It is only meaningful against a
  catalogue that already holds that id -- which board.db does, for all
  thirty-six leagues, courtesy of the daily scrape. Hence the division of
  labour: the scrape DISCOVERS, the stream REFRESHES, and neither replaces the
  other.

  Pure parsing, no database and no socket, so the envelope shape is testable
  against a recorded frame rather than a live page.
  """

  @channel "projection"

  @doc """
  A `%{id:, line:, status:}` from a raw ws_recv payload, or nil.

  nil for everything that is not a projection delta -- `game` channel pushes,
  Centrifugo's own connect/subscribe replies, keepalives, and any shape that
  does not parse. Returning nil rather than raising matters because this runs
  on every frame of a live socket: the 2026-09-15 session pushed 53,000 of
  them, and one unexpected shape must not take the relay down.
  """
  def line_change(raw) when is_binary(raw) do
    # `%{} = push`, not a bare `push`: a literal {"push":null} decodes to a nil
    # here and Map.get(nil, _) raises BadMapError, which on a live socket means
    # one malformed frame taking down the connection. Found by the test that
    # feeds this every shape a socket might plausibly deliver.
    with {:ok, %{"push" => %{} = push}} <- decode(raw),
         @channel <- Map.get(push, "channel"),
         %{"pub" => %{"data" => data}} <- push,
         value when is_map(value) <- Map.get(data, "value", data),
         id when not is_nil(id) <- Map.get(value, "id"),
         line when is_number(line) <- Map.get(value, "line_score") do
      %{id: to_string(id), line: line * 1.0, status: status(value)}
    else
      _ -> nil
    end
  end

  def line_change(_), do: nil

  # PrizePicks reports "pre_game" here where the board table stores the same
  # idea; left as-is rather than remapped, because the scrape's own rows use
  # whatever the API said and a delta inventing a different vocabulary would
  # make the column mean two things depending on who wrote it last.
  defp status(value) do
    case Map.get(value, "status") do
      s when is_binary(s) and s != "" -> s
      _ -> nil
    end
  end

  defp decode(raw) do
    case JSON.decode(raw) do
      {:ok, map} when is_map(map) -> {:ok, map}
      _ -> :error
    end
  rescue
    _ -> :error
  end
end
