defmodule BoardLive.TierProb do
  @moduledoc """
  How often a leg of a given PrizePicks tier actually lands, measured from
  the graded archive.

  WHY A GOBLIN CANNOT BE PRICED LIKE A STANDARD LEG. The devigged book
  probability answers "how likely is this player to clear this number" --
  correct for a standard leg, where the number is the number. A goblin is a
  DISCOUNTED line sold at a reduced payout and a demon an inflated one at a
  boosted payout, so their EV depends on what PrizePicks actually pays and
  how often that softened or stiffened line lands. That is a house behaviour,
  not a player statistic, and it has to be measured rather than derived.

  THE MEASUREMENT BEATS THE INFERENCE, AND BY A LOT. batch_pickem/payouts.py
  carries IMPLIED_GOBLIN_PROB_2PICK = 0.750, inferred by assuming PrizePicks
  holds its house edge constant across entry types -- reasonable when there
  was nothing to check it against. The archive now checks it: goblin legs
  land at about 0.659. Pricing off the inferred number overstates a
  2-pick-with-goblin by roughly 9 EV points.

  This is a direct port of shared/boardedge.py's `tier_prob`, reading the
  same table with the same push exclusion and the same evidence gate, so the
  phone push and the batch report cannot disagree about what a tier is worth.

  Refreshed on a timer rather than per call: it is one aggregate over
  graded_legs, it moves once a day when settlement runs, and the
  recommendations path asks for it on every rebuild.
  """
  use GenServer
  require Logger

  alias BoardLive.Sqlite

  # Below this many distinct games the rate is not a measurement. Matches
  # shared/boardedge.py's MIN_GAMES -- legs inside one game are correlated,
  # so games, not legs, is the sample size that matters.
  @min_games 20
  def min_games, do: @min_games

  # batch_pickem/payouts.py's inferred constants, used only when the archive
  # is too thin. Standard is a true coinflip by construction.
  @fallbacks %{"standard" => 0.5, "goblin" => 0.750, "demon" => 0.250}

  @refresh_ms 30 * 60 * 1000

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc """
  `%{p: float, source: "measured" | "inferred", legs: n, games: n, why: str}`.

  Never raises and never blocks on the database: an unreachable archive
  returns the inferred constant, clearly labelled, because a recommendation
  priced off a guess is fine as long as nothing downstream can mistake it
  for evidence.
  """
  def for_tier(tier) when is_binary(tier) do
    GenServer.call(__MODULE__, {:tier, tier})
  catch
    :exit, _ -> inferred(tier)
  end

  @doc "Every tier at once, for the Docs and Control panels."
  def all do
    Enum.into(@fallbacks, %{}, fn {tier, _} -> {tier, for_tier(tier)} end)
  end

  @impl true
  def init(_) do
    {:ok, %{cache: %{}}, {:continue, :load}}
  end

  @impl true
  def handle_continue(:load, state) do
    schedule_refresh()
    {:noreply, %{state | cache: measure_all()}}
  end

  @impl true
  def handle_info(:refresh, state) do
    schedule_refresh()
    {:noreply, %{state | cache: measure_all()}}
  end

  def handle_info(msg, state) do
    Logger.debug("BoardLive.TierProb: ignoring #{inspect(msg)}")
    {:noreply, state}
  end

  @impl true
  def handle_call({:tier, tier}, _from, state) do
    {:reply, Map.get(state.cache, tier) || inferred(tier), state}
  end

  defp schedule_refresh, do: Process.send_after(self(), :refresh, @refresh_ms)

  defp measure_all do
    Enum.into(@fallbacks, %{}, fn {tier, _} -> {tier, measure(tier)} end)
  end

  defp measure(tier) do
    # is_push = 0 on BOTH sides of the rate: a pushed leg produced no
    # decision, so counting it in the denominator alone would drag every
    # tier's rate toward zero.
    rows =
      Sqlite.query(
        db_path(),
        "SELECT COUNT(*) AS legs, COUNT(DISTINCT game_id) AS games, " <>
          "AVG(over_hit) AS rate FROM graded_legs " <>
          "WHERE tier = ? AND is_push = 0",
        [tier],
        [:legs, :games, :rate]
      )

    case rows do
      [%{legs: legs, games: games, rate: rate}]
      when is_number(rate) and is_integer(games) and games >= @min_games ->
        %{
          tier: tier,
          p: rate,
          source: "measured",
          legs: legs,
          games: games,
          why: "#{legs} legs across #{games} games"
        }

      [%{games: games}] when is_integer(games) ->
        inferred(tier, games)

      _ ->
        inferred(tier)
    end
  rescue
    _ -> inferred(tier)
  end

  defp inferred(tier, games \\ 0) do
    %{
      tier: tier,
      p: Map.get(@fallbacks, tier, 0.5),
      source: "inferred",
      legs: 0,
      games: games,
      why: "only #{games} game(s) -- below #{@min_games}, so the inferred constant stands"
    }
  end

  defp db_path,
    do: Path.join(Application.get_env(:board_live, :repo_root, "."), "data/board.db")
end
