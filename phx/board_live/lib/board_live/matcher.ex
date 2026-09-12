defmodule BoardLive.Matcher do
  @moduledoc """
  In-memory matching: for every live/replayed quote on "board:ticks", check
  whether BoardLive.Board has a PrizePicks row for the same player and
  (mapped) market, and if so devig the quote's price and broadcast a match
  on "board:matched".

  Deliberately narrower than batch_pickem/match.py -- see BoardLive.MarketMap
  for why the market coverage is a subset, not a port. What IS faithful:
  the join key (BoardLive.Names.name_key, same algorithm as shared/names.py)
  and the devig math (BoardLive.Devig, same formula as shared/devig.py).

  One consumer process, not one-per-quote: matching a single row against an
  ETS-backed index is cheap (a hash lookup, not a scan), so there's no need
  for the GenServer-per-market design discussed for the eventual full
  migration -- that pattern earns its keep at a scale this hasn't reached.
  """
  use GenServer
  require Logger

  alias BoardLive.{Board, Devig, MarketMap, Names}

  @in_topic "board:ticks"
  @out_topic "board:matched"
  @log_every_n 25
  def topic, do: @out_topic

  def start_link(_opts),
    do: GenServer.start_link(__MODULE__, %{matched: 0, seen: 0}, name: __MODULE__)

  @doc "Cumulative ticks seen and matches made -- for the control panel."
  def stats, do: GenServer.call(__MODULE__, :stats)

  @impl true
  def init(state) do
    Phoenix.PubSub.subscribe(BoardLive.PubSub, @in_topic)
    {:ok, state}
  end

  @impl true
  def handle_call(:stats, _from, state) do
    {:reply, %{seen: state.seen, matched: state.matched}, state}
  end

  @impl true
  def handle_info({:tick, quote_}, state) do
    state = %{state | seen: state.seen + 1}

    case match(quote_) do
      nil ->
        {:noreply, state}

      matched ->
        Phoenix.PubSub.broadcast(BoardLive.PubSub, @out_topic, {:matched, matched})
        count = state.matched + 1

        if rem(count, @log_every_n) == 0 do
          Logger.info("BoardLive.Matcher: #{count} matches so far")
        end

        {:noreply, %{state | matched: count}}
    end
  end

  @doc false
  # Public and pure (given the board index, passed as `board_rows` instead
  # of read from ETS inside) so this is testable without starting the
  # Board/PubSub processes -- same reasoning as everywhere else tonight.
  def match(quote_, board_rows \\ nil) do
    rows = board_rows || Board.rows_for(Names.name_key(quote_.player))

    with stat_type when not is_nil(stat_type) <- MarketMap.to_stat_type(quote_.market),
         candidates when candidates != [] <- Enum.filter(rows, &(&1.stat_type == stat_type)),
         %{prob_over: p_over, prob_under: p_under} <-
           safe_devig(quote_.over_american, quote_.under_american) do
      row = Enum.min_by(candidates, &abs(&1.line_score - quote_.line))

      %{
        player: quote_.player,
        league: row.league,
        market: stat_type,
        book: quote_.book,
        book_line: quote_.line,
        pp_line: row.line_score,
        pp_tier: row.tier,
        pp_is_discounted: row.is_discounted,
        line_match: row.line_score == quote_.line,
        fair_prob_over: Float.round(p_over, 4),
        fair_prob_under: Float.round(p_under, 4),
        at: DateTime.utc_now()
      }
    else
      _ -> nil
    end
  end

  # devig_two_way/2 assumes real odds on both sides; a quote that slipped
  # through with a zero or otherwise invalid price shouldn't crash the
  # matcher, just fail to match.
  defp safe_devig(over, under) do
    Devig.devig_two_way(over, under)
  rescue
    _ -> nil
  end
end
