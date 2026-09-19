defmodule BoardLive.Recommendations.Universe do
  @moduledoc """
  Every prop currently worth considering -- the pool both the Recommendations
  tab and the phone push choose from.

  WHY THIS EXISTS: THEY WERE CHOOSING FROM ALMOST NOTHING.

  Both sides kept their own rolling list of recent matches and ranked THAT,
  so "the best play" meant "the best of whatever happened to stream past in
  the last few minutes":

    * the dashboard held 25 matches (@max_rows, shared with the Live Board
      table), and the manual push button ranked those 25
    * BoardLive.Recommendations.Pusher held a longer window, so the scheduled
      push and the button could disagree about the best play -- which the
      Shortlist moduledoc explicitly says must never happen
    * batch_pickem reads the WHOLE board, which is why its report looked like
      a different app's output

  A ROLLING LIST IS THE WRONG SHAPE, and raising its cap only delays the
  problem. Matches arrive at roughly 17/second, so ANY count-bounded list is
  a recency window: a prop quoted twenty minutes ago and not since simply
  falls off the end, however good it was. Tomorrow's NFL games are quoted far
  less often than tonight's live MLB, so the list systematically under-weights
  exactly the slate you have time to bet.

  So this is keyed, not queued: the LATEST match per (prop, book). Its size is
  bounded by how many distinct props the books quote (about 1,200 x a few
  books), not by how fast they quote them, and nothing ages out for being
  merely unpopular. Measured against the old shapes on one live board: 25 and
  441 props respectively, versus 1,164 here.

  ETS, read directly, because the tab re-renders several times a second and a
  GenServer.call per render would serialise every reader behind one process --
  the same reasoning as BoardLive.Board.

  WHAT STILL AGES OUT, and must: a game that has started, and a quote old
  enough to be describing a market that has moved. Both are correctness, not
  housekeeping -- see prune/0.
  """
  use GenServer
  require Logger

  alias BoardLive.Consensus

  @table __MODULE__
  @topic "board:matched"

  # Swept on a timer rather than on every insert: a sweep is a full scan and
  # inserts happen ~17 times a second.
  @prune_ms 60_000

  # A quote this old is not describing the current market. Deliberately longer
  # than BoardLive.Consensus's 30-minute corroboration window -- that decides
  # whether two books AGREE, this only decides whether a prop still exists at
  # all, and dropping a prop entirely is the more destructive act of the two.
  @max_age_ms 3 * 60 * 60 * 1000

  # Kept a little past kickoff: PrizePicks and the books both price live, and
  # BoardLive.Board deliberately keeps `in_progress` rows for that reason.
  # Beyond this the prop is history.
  @max_seconds_past_start -30 * 60

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc """
  Every currently-considerable match, newest state per (prop, book).

  Safe before the process has started (returns []), because the dashboard
  mounts in environments where this is not supervised.
  """
  def all do
    :ets.tab2list(@table) |> Enum.map(fn {_key, match} -> match end)
  rescue
    ArgumentError -> []
  end

  @doc """
  Empty the pool. FOR TESTS ONLY.

  This is a process-wide singleton fed by a PubSub topic, so any test that
  broadcasts a match contributes to what every other test sees. Tests that
  assert on the pool's CONTENTS must start from a known state and must not
  run concurrently with another test that broadcasts -- see the dashboard and
  pusher suites, which are `async: false` for exactly this reason.
  """
  def reset do
    :ets.delete_all_objects(@table)
    :ok
  rescue
    ArgumentError -> :ok
  end

  @doc "How many props and entries are held -- for the Control panel."
  def stats do
    entries = :ets.info(@table, :size) || 0
    props = all() |> Enum.map(&Consensus.prop_key/1) |> Enum.uniq() |> length()
    %{entries: entries, props: props}
  rescue
    ArgumentError -> %{entries: 0, props: 0}
  end

  @impl true
  def init(_) do
    :ets.new(@table, [:named_table, :public, :set, read_concurrency: true])
    Phoenix.PubSub.subscribe(BoardLive.PubSub, @topic)
    schedule_prune()
    {:ok, %{}}
  end

  @impl true
  def handle_info({:matched, matched}, state) do
    put(matched)
    {:noreply, state}
  end

  def handle_info(:prune, state) do
    schedule_prune()
    n = prune()
    if n > 0, do: Logger.debug("Universe: pruned #{n}")
    {:noreply, state}
  end

  def handle_info(msg, state) do
    Logger.debug("Universe: ignoring #{inspect(msg)}")
    {:noreply, state}
  end

  @doc false
  def put(matched) do
    # KEYED ON (prop, book), which is what makes this a set of current
    # opinions rather than a log of arrivals. The same book re-quoting the
    # same prop replaces its own previous entry instead of accumulating, so
    # a heavily-quoted prop cannot crowd out a quiet one.
    key = {Consensus.prop_key(matched), Map.get(matched, :book)}
    :ets.insert(@table, {key, matched})
    :ok
  rescue
    ArgumentError -> :ok
  end

  @doc """
  Drop what can no longer be bet, returning how many went.

  Two rules, both correctness rather than memory management:

    * the game has started (past @max_seconds_past_start). Ranking a prop
      whose game is over is how the Recommendations tab came to show finished
      games as bets.
    * the quote is older than @max_age_ms. A price from three hours ago is not
      a current opinion, and consensus built from stale quotes looks like more
      evidence while being less.
  """
  def prune do
    now = System.os_time(:millisecond)

    stale =
      :ets.foldl(
        fn {key, m}, acc ->
          if expired?(m, now), do: [key | acc], else: acc
        end,
        [],
        @table
      )

    Enum.each(stale, &:ets.delete(@table, &1))
    length(stale)
  rescue
    ArgumentError -> 0
  end

  defp expired?(m, now) do
    started_long_ago?(Map.get(m, :secs_to_game)) or too_old?(Map.get(m, :at), now)
  end

  # nil secs_to_game is NOT expired: a board row with no start time is a gap
  # in the data, and deleting props because of it would quietly shrink the
  # pool for a reason unrelated to whether they are bettable.
  defp started_long_ago?(nil), do: false
  defp started_long_ago?(s) when is_number(s), do: s < @max_seconds_past_start
  defp started_long_ago?(_), do: false

  defp too_old?(%DateTime{} = at, now),
    do: now - DateTime.to_unix(at, :millisecond) > @max_age_ms

  defp too_old?(_, _), do: false

  defp schedule_prune, do: Process.send_after(self(), :prune, @prune_ms)
end
