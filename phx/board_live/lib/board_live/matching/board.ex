defmodule BoardLive.Board do
  @moduledoc """
  Holds the current PrizePicks board in memory, indexed by BoardLive.Names'
  name_key for BoardLive.Matcher to look up against live quotes.

  Reads data/board_latest.jsonl -- written solely by
  batch_pickem/scrape.py's scheduled headed-Chrome scrape. The browser
  extension's own live captures go somewhere else entirely
  (data/board.db, via shared/boardstore.py's upsert/2 -- see
  BoardLive.Relay, which reads the same extension traffic but doesn't
  write board.db yet either), not this file -- an earlier version of
  this comment said both wrote here, which was never accurate. Read-only,
  same principle as BoardLive.Replay: this doesn't scrape or drive a
  browser itself, it reads what Python's board capture already wrote
  down. 30MB and finite (unlike the multi-GB, ever-growing ParlayAPI
  event log), so this reads the WHOLE file rather than a bounded prefix
  -- there's no reason to see only part of today's board.

  Reloads every @reload_interval_ms for the same reason Replay does: the
  scheduled scrape rewrites this file periodically, and a snapshot taken
  once at boot would go stale silently.
  """
  use GenServer
  require Logger

  alias BoardLive.Names

  @reload_interval_ms 5 * 60 * 1000

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc "All board rows for a player, by their (already-computed) name_key. [] if none."
  def rows_for(name_key) do
    case :ets.lookup(__MODULE__, name_key) do
      [{^name_key, rows}] -> rows
      [] -> []
    end
  end

  @doc false
  def row_count, do: GenServer.call(__MODULE__, :row_count)

  @impl true
  def init(_init_arg) do
    :ets.new(__MODULE__, [:named_table, :public, :set, read_concurrency: true])
    {:ok, %{loaded_players: 0}, {:continue, :load}}
  end

  @impl true
  def handle_continue(:load, state) do
    state = reload(state)
    schedule_reload()
    {:noreply, state}
  end

  @impl true
  def handle_info(:reload, state) do
    schedule_reload()
    {:noreply, reload(state)}
  end

  @impl true
  def handle_call(:row_count, _from, state), do: {:reply, state.loaded_players, state}

  defp schedule_reload, do: Process.send_after(self(), :reload, @reload_interval_ms)

  defp reload(state) do
    index = load_index()
    :ets.delete_all_objects(__MODULE__)
    Enum.each(index, fn {key, rows} -> :ets.insert(__MODULE__, {key, rows}) end)

    if map_size(index) == 0 do
      Logger.warning("BoardLive.Board: no board rows loaded from #{board_path()}")
    else
      Logger.info("BoardLive.Board: indexed #{map_size(index)} players from the board")
    end

    %{state | loaded_players: map_size(index)}
  end

  defp board_path do
    root = Application.get_env(:board_live, :repo_root, ".")
    Path.join(root, "data/board_latest.jsonl")
  end

  defp load_index do
    path = board_path()

    if File.exists?(path) do
      path
      |> File.stream!()
      |> Stream.map(&safe_decode/1)
      |> Stream.filter(&is_map/1)
      |> Enum.to_list()
      |> index_rows()
    else
      %{}
    end
  rescue
    e ->
      Logger.warning("BoardLive.Board: could not read board (#{Exception.message(e)})")
      %{}
  end

  defp safe_decode(line) do
    case JSON.decode(line) do
      {:ok, decoded} -> decoded
      _ -> nil
    end
  rescue
    _ -> nil
  end

  @doc false
  # Public, pure, and separate from the file read so it's testable with
  # small fixtures instead of the real 30MB board -- same split as
  # BoardLive.Replay's real_two_sided_player_prop?/to_quote.
  def index_rows(raw_rows) do
    raw_rows
    |> Enum.filter(&valid_row?/1)
    |> Enum.group_by(&Names.name_key(&1["player_display_name"]), &row_summary/1)
  end

  defp valid_row?(row) do
    is_binary(row["player_display_name"]) and
      is_binary(row["stat_type"]) and
      is_number(row["line_score"])
  end

  defp row_summary(row) do
    %{
      player: row["player_display_name"],
      player_team: row["player_team"],
      league: row["league"],
      stat_type: row["stat_type"],
      line_score: row["line_score"] * 1.0,
      tier: row["tier"] || "standard",
      is_discounted: !!row["is_discounted"]
    }
  end
end
