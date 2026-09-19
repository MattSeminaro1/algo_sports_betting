defmodule BoardLive.MoveRecorder do
  @moduledoc """
  Writes a row to board.db's `line_moves` every time a line or price actually
  CHANGED -- the SQLite counterpart to BoardLive.Archive's JSONL.

  WHY BOTH. The archive keeps every observation, which is what makes it the
  complete record; but SQLite cannot read it, so answering "how did this line
  move, and did it hit" meant a separate DuckDB file and a rebuild step. The
  movement is already computed here at match time. Writing the CHANGES to
  board.db puts the whole question in one live SQLite view (`v_edge`) that
  DBeaver already has open.

  This is not a second source of truth. The archive stays authoritative and
  complete; this is a 40x-smaller index into the same facts, and it can be
  rebuilt from the archive if it is ever lost.

  THE 40x IS WHAT MAKES IT VIABLE. The same quote re-arrives every few
  seconds, so a line held for six hours is ~300 identical observations.
  Measured over one real day: 269,471 observations, 6,725 actual changes.
  Writing all 269,471 to SQLite would be ~3 writes/sec of pure duplication,
  holding the write lock against Python's writers for nothing.

  STATE IS PER (projection_id, book), because those are the two things that
  make a series a series. Dropping `book` pools seven bookmakers who disagree
  by a point at any instant, and every disagreement would look like a move.
  Dropping projection_id pools two different games for the same player.

  ON RESTART the map is empty, so the first observation of each series writes
  one row. That is correct rather than wasteful: a restart IS a discontinuity,
  and the alternative (reading the last state back out of SQLite for ~5,000
  series at boot) would spend a real query to save ~5,000 rows a restart.
  """
  use GenServer
  require Logger

  alias BoardLive.Relay.Store

  @topic "board:matched"

  # Batch window. Matches arrive in bursts (a websocket frame carries many
  # quotes), so a short flush turns a burst of single-row transactions into
  # one. Long enough to coalesce a frame, short enough that `v_edge` is
  # current to the second for anyone watching it.
  @flush_ms 1_000

  def start_link(_opts),
    do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc "Cumulative rows written and states tracked -- for the control panel."
  def stats, do: GenServer.call(__MODULE__, :stats)

  @impl true
  def init(_) do
    Phoenix.PubSub.subscribe(BoardLive.PubSub, @topic)
    schedule_flush()
    {:ok, %{last: %{}, pending: [], written: 0, skipped: 0}}
  end

  @impl true
  def handle_call(:stats, _from, state) do
    {:reply,
     %{written: state.written, skipped: state.skipped, series: map_size(state.last)}, state}
  end

  @impl true
  def handle_info({:matched, matched}, state) do
    {:noreply, note(state, matched)}
  end

  def handle_info(:flush, state) do
    schedule_flush()
    {:noreply, flush(state)}
  end

  # Same reasoning as every other GenServer here: an unrecognised message is a
  # log line, never a crash. See BoardLive.ParlaySocket's own catch-all and
  # the 2026-09-15 outage that motivated it.
  def handle_info(msg, state) do
    Logger.debug("BoardLive.MoveRecorder: ignoring #{inspect(msg)}")
    {:noreply, state}
  end

  @doc false
  # Public and pure so the change detection is testable without PubSub, a
  # database, or a running process -- the same reasoning as BoardLive.Matcher.
  def note(state, matched) do
    key = series_key(matched)
    now = state_of(matched)

    cond do
      # No book quote: nothing to compare, nothing moved. Archived elsewhere.
      is_nil(Map.get(matched, :book_line)) ->
        %{state | skipped: state.skipped + 1}

      Map.get(state.last, key) == now ->
        %{state | skipped: state.skipped + 1}

      true ->
        %{
          state
          | last: Map.put(state.last, key, now),
            pending: [matched | state.pending]
        }
    end
  end

  @doc false
  def series_key(m), do: {Map.get(m, :projection_id), Map.get(m, :book)}

  @doc false
  # WHAT COUNTS AS "the same state". secs_to_game is deliberately absent: it
  # changes on every observation by definition, so including it would make
  # every observation a change and defeat the whole mechanism.
  def state_of(m) do
    {Map.get(m, :pp_line), Map.get(m, :book_line), Map.get(m, :over_american),
     Map.get(m, :under_american)}
  end

  defp flush(%{pending: []} = state), do: state

  defp flush(state) do
    rows = Enum.reverse(state.pending)
    n = Store.record_moves(db_path(), rows)

    if n < length(rows) do
      Logger.warning(
        "BoardLive.MoveRecorder: wrote #{n} of #{length(rows)} line moves"
      )
    end

    %{state | pending: [], written: state.written + n}
  end

  defp schedule_flush, do: Process.send_after(self(), :flush, @flush_ms)

  defp db_path,
    do: Path.join(Application.get_env(:board_live, :repo_root, "."), "data/board.db")
end
