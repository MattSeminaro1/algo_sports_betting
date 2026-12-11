defmodule BoardLive.Lineups do
  @moduledoc """
  Whether a player is actually starting tonight.

  A prop on a scratched player is not a bet with bad odds -- it is not a bet.
  The leg voids and the entry re-prices a size down, which is a different
  outcome from the one every EV number in this app describes, so "is he
  playing" is a question worth asking before "is the number soft".

  FED BY PYTHON, READ HERE. run/sync_lineups.py fetches MLB's free feed and
  writes `lineups` in board.db; this reads it. The fetch stays in Python
  because that is where the MLB Stats client already lives, and growing a
  second one here would be two clients to keep honest.

  THREE ANSWERS, NOT TWO, and the third is the one that matters:

    * `:confirmed`   -- in a posted batting order, or a probable pitcher
    * `:unconfirmed` -- MLB, lineups ARE posted for today, and this player is
                        not in them. A real negative signal.
    * `:unknown`     -- no lineup data applies. Every non-MLB league (there is
                        no NFL or CFB schedule client in the repo), and MLB
                        before the day's lineups are posted.

  Collapsing `:unknown` into `:unconfirmed` would mark every football prop as
  benched, which is both wrong and would silently empty the push on a Sunday.
  Collapsing it into `:confirmed` would claim evidence that does not exist.
  It is its own answer because it is its own situation.

  STALENESS IS PART OF THE ANSWER. A lineup posted at noon is not final, so
  `age_minutes` travels with the confirmation rather than being discarded.
  """
  use GenServer
  require Logger

  alias BoardLive.Sqlite

  @refresh_ms 10 * 60 * 1000

  # Only MLB has a lineup feed here. Compared case-insensitively against the
  # board's own league string.
  @covered ~w(mlb mlblive)

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc """
  `:confirmed | :unconfirmed | :unknown` for one player in one league.

  Never raises and never blocks on a missing process: an unreachable table
  answers `:unknown`, which is the honest degradation -- it says nothing
  rather than asserting a scratch.
  """
  def status(player, league, team \\ nil) do
    GenServer.call(__MODULE__, {:status, player, league, team})
  catch
    :exit, _ -> :unknown
  end

  @doc "Slot, expected PA and how stale the confirmation is. nil if not confirmed."
  def detail(player, league) do
    GenServer.call(__MODULE__, {:detail, player, league})
  catch
    :exit, _ -> nil
  end

  @doc "Row counts and freshness, for the Control panel."
  def stats do
    GenServer.call(__MODULE__, :stats)
  catch
    :exit, _ -> %{rows: 0, date: nil}
  end

  @impl true
  def init(_), do: {:ok, %{by_key: %{}, date: nil, batting_orders: MapSet.new()}, {:continue, :load}}

  @impl true
  def handle_continue(:load, _state) do
    schedule_refresh()
    {:noreply, load()}
  end

  @impl true
  def handle_info(:refresh, _state) do
    schedule_refresh()
    {:noreply, load()}
  end

  def handle_info(msg, state) do
    Logger.debug("BoardLive.Lineups: ignoring #{inspect(msg)}")
    {:noreply, state}
  end

  @impl true
  def handle_call({:status, player, league, team}, _from, state) do
    {:reply, do_status(state, player, league, team), state}
  end

  def handle_call({:detail, player, league}, _from, state) do
    reply =
      if do_status(state, player, league, nil) == :confirmed,
        do: Map.get(state.by_key, key(player)),
        else: nil

    {:reply, reply, state}
  end

  def handle_call(:stats, _from, state) do
    {:reply, %{rows: map_size(state.by_key), date: state.date}, state}
  end

  defp do_status(state, player, league, team) do
    cond do
      # No feed for this league at all. Not a scratch -- an unknowable.
      not covered?(league) -> :unknown
      # MLB, but nothing posted yet today. Also not a scratch.
      map_size(state.by_key) == 0 -> :unknown
      Map.has_key?(state.by_key, key(player)) -> :confirmed
      # ABSENT, BUT IS HIS TEAM EVEN POSTED YET?
      #
      # Teams post at different times, and a PROBABLE PITCHER is announced
      # long before the batting order. Found live: the Yankees had exactly
      # one row -- their starter -- so every Yankees hitter read as a
      # confirmed scratch when in truth nothing was known about them, and
      # would have been dropped from the push outright.
      #
      # A team is only able to produce a scratch once its HITTERS are up.
      # Without a team we cannot ask, so we do not guess: :unknown keeps the
      # leg and lets the numbers decide, which is the safe direction for a
      # signal that removes plays.
      is_nil(team) -> :unknown
      MapSet.member?(state.batting_orders, team) -> :unconfirmed
      true -> :unknown
    end
  end

  defp covered?(nil), do: false
  defp covered?(league), do: String.downcase(to_string(league)) in @covered

  # The SAME normalisation shared/names.py's name_key applies, because the
  # rows were written with it: downcase, strip punctuation, collapse spaces.
  # A mismatch here reads as "everyone is scratched", which would empty the
  # push rather than erroring.
  @doc false
  def key(nil), do: ""

  def key(name) do
    name
    |> to_string()
    |> String.downcase()
    |> String.replace(~r/[^a-z0-9\s]/u, "")
    |> String.replace(~r/\s+/, " ")
    |> String.trim()
  end

  defp schedule_refresh, do: Process.send_after(self(), :refresh, @refresh_ms)

  defp load do
    today = local_today()

    rows =
      Sqlite.query(
        db_path(),
        "SELECT player_key, role, team, slot, expected_pa, updated " <>
          "FROM lineups WHERE game_date = ?",
        [today],
        [:player_key, :role, :team, :slot, :expected_pa, :updated]
      )

    by_key =
      Enum.into(rows, %{}, fn r ->
        {r.player_key,
         %{
           role: r.role,
           team: r.team,
           slot: r.slot,
           expected_pa: r.expected_pa,
           age_minutes: age_minutes(r.updated)
         }}
      end)

    # Which teams have a real BATTING ORDER up, as distinct from just an
    # announced starter. Only these can produce a meaningful "not in the
    # lineup" answer -- see do_status/4.
    batting_orders =
      rows
      |> Enum.filter(&(&1.role == "hitter" and &1.team not in [nil, ""]))
      |> MapSet.new(& &1.team)

    if map_size(by_key) > 0 do
      Logger.info(
        "BoardLive.Lineups: #{map_size(by_key)} confirmed for #{today}, " <>
          "#{MapSet.size(batting_orders)} batting orders posted"
      )
    end

    %{by_key: by_key, date: today, batting_orders: batting_orders}
  rescue
    e ->
      Logger.warning("BoardLive.Lineups: load failed (#{Exception.message(e)})")
      %{by_key: %{}, date: nil, batting_orders: MapSet.new()}
  end

  defp age_minutes(ts) when is_number(ts) do
    round((System.os_time(:millisecond) / 1000.0 - ts) / 60.0)
  end

  defp age_minutes(_), do: nil

  @doc false
  # THE LOCAL DATE, NOT THE UTC ONE, because that is what the writer stores.
  #
  # run/sync_lineups.py stamps `game_date` with Python's datetime.date.today(),
  # which is the LOCAL calendar date -- the right choice, since an MLB slate
  # belongs to a local day. Reading it back with Date.utc_today() disagreed
  # from 19:00 local (00:00 UTC) until midnight: Elixir asked for a date the
  # writer had not written, got no rows, and every player resolved to
  # :unknown. MLB scratch detection was therefore silently off for five hours
  # every evening -- precisely the window a night slate is bet in.
  #
  # BoardLive.LocalTime already carries the America/Chicago rule for the
  # dashboard's timestamps; this is the same wall clock.
  def local_today do
    DateTime.utc_now()
    |> BoardLive.LocalTime.to_local()
    |> NaiveDateTime.to_date()
    |> Date.to_iso8601()
  end

  defp db_path,
    do: Path.join(Application.get_env(:board_live, :repo_root, "."), "data/board.db")
end
