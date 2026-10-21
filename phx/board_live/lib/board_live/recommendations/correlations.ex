defmodule BoardLive.Recommendations.Correlations do
  @moduledoc """
  Measured correlation between two legs of one entry.

  Every EV in this app has assumed the legs are independent. For legs in
  different games that is very nearly true; for two props on the same player,
  or on teammates, it is plainly false, and BoardLive.Recommendations.Shortlist
  excluded same-team pairs outright rather than price them wrongly.

  It no longer has to. shared/correlations.py measures lift from the graded
  archive -- `P(both hit) / (P(a) * P(b))`, a self-join over real outcomes
  rather than a stat model -- and writes it to `correlations_by_tier` in
  board.db. This reads it. Measured 2026-09-21 over ~1.5M pairs:

      rel           standard   pooled     what it means
      same_player     ~1.33     1.649     a player's props move together, hard
      same_team        1.189    1.165     teammates share a scoring environment
      opponent         1.073    1.070     opposing sides of ONE game

  RE-MEASURED EVERY MORNING (run/settle_outcomes.py calls
  shared.correlations.refresh), so that table is history, not the numbers in
  use. 2026-10-20, over ~23M same-team pairs once football and NBA had joined
  the archive: same_team standard 1.020 (split halves 1.032 / 1.010),
  pooled 1.066; same_player standard 1.395. A standard same-team lift that
  close to 1 is inside @flat, so it is applied as independence -- standard
  teammates get no boost today, which is the measurement, not a fault.

  PAIR-SPECIFIC LIFTS ARE NOT USED, and that is the finding the Python module
  already paid for: split-half r = 0.027 for player pairs. "Judge and Soto
  together on 120 shared games" is mostly noise, and reaching for its magnitude
  is how a builder talks itself into a stack. Lift is pooled by RELATIONSHIP.

  THE ONE PLACE THIS DELIBERATELY DIVERGES FROM PYTHON.
  shared/correlations.py's `relationship/2` returns `opponent` for ANY pair
  that is not same-player or same-team -- including two players in DIFFERENT
  GAMES. But every measured pair comes from a self-join carrying
  `ON b.game_id = a.game_id`, so `opponent` means "opposing sides of the same
  game" and nothing else. Applying it across games attaches a same-game
  correlation to legs that genuinely are independent. Measured on a real
  three-leg spread -- an entry `_pick_spread` builds to be "uncorrelated by
  construction" -- that inflates the joint from 0.216 to 0.267 and the
  reported EV from +29.6% to +60.3%.

  So here, only relationships that are same-game BY CONSTRUCTION get a lift:
  same player, and same team. Everything else is independent. This app cannot
  reliably tell a same-game opponent from a different-game one -- board rows
  carry `game_id` for MLB only, and a shared start time is not enough when a
  dozen games kick off at once -- and the safe side of that uncertainty is the
  one that does not inflate its own EV.
  """
  use GenServer
  require Logger

  alias BoardLive.Sqlite

  # shared/correlations.py's FLAT. Below this, a lift is false precision:
  # applying a 1.004 correction invites treating any deviation as signal.
  @flat 0.02
  def flat, do: @flat

  # shared/correlations.py's MAX_LIFT_BOOST. A pairwise product OVERSTATES the
  # true multi-way joint and the error grows with entry size; 1.35 is roughly
  # two same-team pairs' worth, beyond which the approximation is asserting
  # rather than measuring.
  @max_boost 1.35
  def max_boost, do: @max_boost

  # Tier used when two legs do not share one. A cross-tier pair has no single
  # base rate, and lift without one is not a quantity, so it falls back to the
  # pooled row -- the honest answer for a bet spanning two populations.
  @all_tiers "*"

  @refresh_ms 60 * 60 * 1000

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc """
  Pooled lift for a relationship within a tier. 1.0 when unmeasured, too thin,
  or close enough to independence that a correction would be noise.
  """
  def lift(rel, tier \\ @all_tiers) do
    GenServer.call(__MODULE__, {:lift, rel, tier})
  catch
    :exit, _ -> 1.0
  end

  @doc """
  `:same_player | :same_team | :independent` for two legs.

  Never `:opponent` -- see the moduledoc. A pair this cannot prove shares a
  game is treated as independent.
  """
  def relationship(a, b) do
    cond do
      same?(a, b, :player) -> :same_player
      same?(a, b, :team) -> :same_team
      true -> :independent
    end
  end

  defp same?(a, b, key) do
    va = Map.get(a, key)
    vb = Map.get(b, key)
    va not in [nil, ""] and va == vb
  end

  @doc """
  Joint probability of an all-must-hit entry, correlation included.

  Independence gives the product; each correlated PAIR multiplies it by that
  relationship's lift. Pairwise, because a true three-way joint needs orders
  of magnitude more data than the archive holds -- and capped at
  @max_boost, because the approximation errs HIGH exactly where it matters.

  Returns `%{independent:, joint:, boost:, pairs:}` so a caller can show both
  numbers. Showing only the boosted one hides the assumption.
  """
  def joint(legs) when is_list(legs) do
    independent =
      Enum.reduce(legs, 1.0, fn l, acc -> acc * (Map.get(l, :prob) || 0.0) end)

    if independent <= 0 or length(legs) < 2 do
      %{independent: independent, joint: independent, boost: 1.0, pairs: []}
    else
      {boost, pairs} = pair_boost(legs)
      capped = min(boost, @max_boost)

      %{
        independent: independent,
        joint: min(independent * capped, 1.0),
        boost: Float.round(capped, 3),
        pairs: pairs
      }
    end
  end

  defp pair_boost(legs) do
    indexed = Enum.with_index(legs)

    for {a, i} <- indexed, {b, j} <- indexed, i < j, reduce: {1.0, []} do
      {boost, pairs} ->
        rel = relationship(a, b)
        l = if rel == :independent, do: 1.0, else: lift(rel, pair_tier(a, b))

        if abs(l - 1.0) < @flat do
          {boost, pairs}
        else
          {boost * l,
           pairs ++
             [%{a: Map.get(a, :player), b: Map.get(b, :player), rel: rel, lift: Float.round(l, 3)}]}
        end
    end
  end

  @doc false
  def pair_tier(a, b) do
    ta = Map.get(a, :tier) || "standard"
    tb = Map.get(b, :tier) || "standard"
    if ta == tb and ta in ~w(standard demon goblin), do: ta, else: @all_tiers
  end

  @impl true
  def init(_), do: {:ok, %{lifts: %{}}, {:continue, :load}}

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
    Logger.debug("Correlations: ignoring #{inspect(msg)}")
    {:noreply, state}
  end

  @impl true
  def handle_call({:lift, rel, tier}, _from, state) do
    value =
      Map.get(state.lifts, {to_string(rel), tier}) ||
        Map.get(state.lifts, {to_string(rel), @all_tiers}) ||
        1.0

    # Flattened HERE as well as in pair_boost, so a caller asking directly
    # never receives a number the builder would have ignored.
    {:reply, if(abs(value - 1.0) < @flat, do: 1.0, else: value), state}
  end

  defp schedule_refresh, do: Process.send_after(self(), :refresh, @refresh_ms)

  defp load do
    # Only the POOLED rows (stat_a = stat_b = '*'). Stat-pair rows exist but
    # do not replicate for the relationships this uses -- see the moduledoc.
    rows =
      Sqlite.query(
        db_path(),
        "SELECT rel, tier, lift, pairs FROM correlations_by_tier " <>
          "WHERE stat_a = '*' AND stat_b = '*'",
        [],
        [:rel, :tier, :lift, :pairs]
      )

    lifts =
      rows
      |> Enum.filter(&(is_number(&1.lift) and is_integer(&1.pairs) and &1.pairs >= 500))
      |> Enum.into(%{}, &{{&1.rel, &1.tier}, &1.lift})

    if map_size(lifts) > 0 do
      Logger.info("BoardLive.Recommendations.Correlations: #{map_size(lifts)} pooled lifts")
    end

    %{lifts: lifts}
  rescue
    e ->
      Logger.warning("Correlations: load failed (#{Exception.message(e)})")
      %{lifts: %{}}
  end

  defp db_path,
    do: Path.join(Application.get_env(:board_live, :repo_root, "."), "data/board.db")
end
