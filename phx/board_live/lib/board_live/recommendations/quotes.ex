defmodule BoardLive.Recommendations.Quotes do
  @moduledoc """
  What PrizePicks ACTUALLY quoted, as distinct from what the payout table says.

  THE INACCURACY THIS EXISTS FOR. Every EV in this app is
  `joint_probability * multiplier - 1`, and the multiplier came from
  BoardLive.Payouts' published table: 3.0x for a 2-pick, 6.0x for a 3-pick.
  Measured against real placed entries, the app quoted something else often
  enough to matter:

      size    priced   median   p25    n
      2-pick   3.0      3.0     2.5    165
      3-pick   6.0      5.5     5.5     74

  A 3-pick priced at 6.0x and quoted at 5.5x has its EV overstated by about
  ten percentage points, and its breakeven understated: 1/6.0 = 16.7% against
  a real 1/5.5 = 18.2%. That error is in the confident direction, on the
  number a bet is decided by.

  NOT A BETTER CONSTANT, and shared/payoutaudit.py is emphatic about why:

      "The point of the spread is that composition does not predict it --
       two all-standard 3-picks in this account were quoted 6.00x and 5.50x
       -- so the honest use is to price a recommendation across the range
       rather than at any single point in it."

  So this does not replace 6.0 with 5.5. It reports the range, and the
  breakeven a recommendation must clear is taken at the CONSERVATIVE end,
  which is where a marginal entry actually lands about a quarter of the time.
  Being wrong the other way means recommending bets that were never +EV.

  READ FROM `entries`, the same source payoutaudit uses: the quote is
  `amount_to_win_cents / amount_bet_cents`. Protected and promo entries are
  excluded because their ladders are not the Power table.
  """
  use GenServer
  require Logger

  alias BoardLive.Sqlite

  # Below this many observed quotes a percentile is not a measurement.
  # Matches shared/payoutaudit.py's MIN_FOR_BAND.
  @min_for_band 20
  def min_for_band, do: @min_for_band

  @refresh_ms 60 * 60 * 1000

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc """
  `%{n: count, p25: float, median: float, priced: float} | nil` for one size.

  nil when there is not enough evidence, which callers must treat as "use the
  published table and say so" rather than as zero.
  """
  def for_size(n_legs) do
    GenServer.call(__MODULE__, {:size, n_legs})
  catch
    :exit, _ -> nil
  end

  @doc """
  The multiplier a recommendation should have to CLEAR, not the one it is
  advertised at.

  Falls back to the published table when unmeasured.
  """
  def conservative_multiplier(n_legs) do
    case for_size(n_legs) do
      %{p25: p25} when is_number(p25) -> p25
      _ -> BoardLive.Payouts.power_multiplier(n_legs)
    end
  end

  @doc "A one-line note for the push, or nil when there is nothing to warn about."
  def variance_note(n_legs) do
    case for_size(n_legs) do
      %{n: n, median: median, priced: priced} when is_number(priced) ->
        if abs(median - priced) >= 0.05 do
          "#{n_legs}-picks were quoted #{fmt(median)}x on average " <>
            "(#{n} entries) against the #{fmt(priced)}x priced here"
        end

      _ ->
        nil
    end
  end

  defp fmt(v), do: :erlang.float_to_binary(v * 1.0, decimals: 2)

  @impl true
  def init(_), do: {:ok, %{by_size: %{}}, {:continue, :load}}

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
    Logger.debug("BoardLive.Recommendations.Quotes: ignoring #{inspect(msg)}")
    {:noreply, state}
  end

  @impl true
  def handle_call({:size, n}, _from, state) do
    {:reply, Map.get(state.by_size, n), state}
  end

  defp schedule_refresh, do: Process.send_after(self(), :refresh, @refresh_ms)

  defp load do
    rows =
      Sqlite.query(
        db_path(),
        "SELECT parlay_count AS size, " <>
          "CAST(amount_to_win_cents AS REAL) / amount_bet_cents AS quoted " <>
          "FROM entries " <>
          "WHERE parlay_count > 0 AND amount_bet_cents > 0 " <>
          "AND amount_to_win_cents > 0 " <>
          # Protected and promo entries pay on a different ladder, so including
          # them would measure something other than the Power table.
          #
          # BOTH COLUMNS ARE INTEGER 0/1, not text. An earlier version wrote
          # `promo_tag = ''` and matched NOTHING -- SQLite does not coerce
          # 0 to '' -- so every one of the 241 ordinary entries was excluded
          # and the whole measurement silently returned no rows. Python's
          # payoutaudit filters on truthiness (`if r["promo_tag"]`), which is
          # what these clauses reproduce.
          "AND (pick_protection IS NULL OR pick_protection IN (0, '')) " <>
          "AND (promo_tag IS NULL OR promo_tag IN (0, ''))",
        [],
        [:size, :quoted]
      )

    by_size =
      rows
      |> Enum.group_by(& &1.size, & &1.quoted)
      |> Enum.filter(fn {size, qs} -> is_integer(size) and length(qs) >= @min_for_band end)
      |> Enum.into(%{}, fn {size, qs} ->
        sorted = Enum.sort(qs)

        {size,
         %{
           n: length(sorted),
           p25: percentile(sorted, 0.25),
           median: percentile(sorted, 0.50),
           priced: BoardLive.Payouts.power_multiplier(size)
         }}
      end)

    if map_size(by_size) > 0 do
      Logger.info(
        "BoardLive.Recommendations.Quotes: measured sizes #{inspect(Map.keys(by_size))}"
      )
    end

    %{by_size: by_size}
  rescue
    e ->
      Logger.warning("Quotes: load failed (#{Exception.message(e)})")
      %{by_size: %{}}
  end

  @doc false
  # Nearest-rank on an already-sorted list, matching payoutaudit's _pctile.
  def percentile([], _), do: nil

  def percentile(sorted, q) do
    idx = max(0, min(length(sorted) - 1, round(q * (length(sorted) - 1))))
    Enum.at(sorted, idx)
  end

  defp db_path,
    do: Path.join(Application.get_env(:board_live, :repo_root, "."), "data/board.db")
end
