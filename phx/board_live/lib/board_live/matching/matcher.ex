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

  # The three tier values actually observed on the real board (grepped from
  # data/board_latest.jsonl: 28450 demon, 8183 goblin, 6980 standard).
  # "flash" is not currently a `tier` value in the data -- flash sales show
  # up as a non-null flash_sale_line_score instead, a different field this
  # doesn't read yet -- so it's deliberately not offered as a filter option
  # that would silently match nothing.
  @all_tiers ~w(standard demon goblin)
  def all_tiers, do: @all_tiers

  # WHAT MATCHES BY DEFAULT: standard only. Demon and goblin are still offered
  # in the control panel and still match when explicitly selected -- they are
  # simply off unless asked for.
  #
  # Note what this costs, because the numbers above make it easy to miss:
  # standard is the MINORITY of the board (6,980 standard against 28,450 demon
  # and 8,183 goblin). Defaulting to standard therefore drops roughly four
  # fifths of the candidate rows, and the matched-row count falling sharply
  # after this change is the filter working, not the feed breaking.
  @default_tiers ~w(standard)
  def default_tiers, do: @default_tiers

  def start_link(_opts) do
    GenServer.start_link(
      __MODULE__,
      %{matched: 0, seen: 0, tier_filter: MapSet.new(@default_tiers), unmapped_markets: %{}},
      name: __MODULE__
    )
  end

  @doc """
  Cumulative ticks seen and matches made -- for the control panel.

  `unmapped_markets` is a market_key-to-count map of every
  ParlayAPI market this Matcher has seen that BoardLive.MarketMap doesn't
  know a stat_type for -- the same gap run/coverage_audit.py exists to
  surface on the Python side, with no equivalent here until now. This is
  deliberately observability, not a guess: MarketMap's own moduledoc
  explains why a wrong guess ("scored a perfect token-overlap match and
  was still wrong") is worse than the current "simply doesn't match"
  failure mode, so this counts what's missing for a human to verify and
  add, rather than silently attempting to fill the gap itself.
  """
  def stats, do: GenServer.call(__MODULE__, :stats)

  @doc "Currently allowed tiers, as a sorted list -- for the control panel."
  def tier_filter, do: GenServer.call(__MODULE__, :tier_filter)

  @doc """
  Replace which tiers count as a valid match -- e.g. `["demon"]` to match
  only demon lines, or `[]` to stop matching (and therefore streaming
  matches for) any tier at all. Takes effect on the next tick; already-
  broadcast matches (and anything already in BoardLive.Archive) aren't
  retroactively un-matched.
  """
  def set_tier_filter(tiers) when is_list(tiers) do
    GenServer.call(__MODULE__, {:set_tier_filter, MapSet.new(tiers)})
  end

  @impl true
  def init(state) do
    Phoenix.PubSub.subscribe(BoardLive.PubSub, @in_topic)
    {:ok, state}
  end

  @impl true
  def handle_call(:stats, _from, state) do
    {:reply,
     %{seen: state.seen, matched: state.matched, unmapped_markets: state.unmapped_markets}, state}
  end

  def handle_call(:tier_filter, _from, state) do
    {:reply, Enum.sort(state.tier_filter), state}
  end

  def handle_call({:set_tier_filter, tiers}, _from, state) do
    {:reply, :ok, %{state | tier_filter: tiers}}
  end

  @impl true
  def handle_info({:tick, quote_}, state) do
    state =
      %{state | seen: state.seen + 1}
      |> track_unmapped_market(quote_)

    case match(quote_, nil, state.tier_filter) do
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
  # Public and pure (given the board index and tier filter as arguments
  # rather than read from GenServer state) so this is testable without
  # starting the Board/PubSub/Matcher processes -- same reasoning as
  # everywhere else tonight. tier_filter defaults to "every tier" so
  # existing callers (and tests) that don't care about tiers keep working
  # unchanged.
  def match(quote_, board_rows \\ nil, tier_filter \\ nil) do
    rows = board_rows || Board.rows_for(Names.name_key(quote_.player))
    # @default_tiers, not @all_tiers: a caller that passes no filter should get
    # what the running system actually does, not a more permissive answer that
    # only this function would ever give.
    tiers = tier_filter || MapSet.new(@default_tiers)

    with stat_type when not is_nil(stat_type) <- MarketMap.to_stat_type(quote_.market),
         by_stat <- Enum.filter(rows, &(&1.stat_type == stat_type)),
         candidates when candidates != [] <- Enum.filter(by_stat, &(&1.tier in tiers)),
         %{prob_over: p_over, prob_under: p_under} <-
           safe_devig(quote_.over_american, quote_.under_american) do
      row = Enum.min_by(candidates, &abs(&1.line_score - quote_.line))

      %{
        player: quote_.player,
        # Map.get, not quote_.sport: fixtures/tests built before the sport
        # tag existed (and any quote that slips through without one) must
        # not KeyError here -- nil is a legitimate "unknown", not a bug.
        sport: Map.get(quote_, :sport),
        league: row.league,
        player_team: row.player_team,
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

  # Checked independently of match/3's own MarketMap lookup (a small,
  # deliberate duplication) rather than having match/3 report it: match/3
  # returns a bare nil on every failure path (unmapped market, no board
  # row, wrong tier, bad odds alike) precisely so its existing tests and
  # callers don't have to distinguish reasons -- richening that contract
  # just for this would touch every caller for one narrow need. A quote's
  # market key is unbounded (whatever ParlayAPI happens to send), so this
  # is a plain map, not a fixed-key counter -- Map.update handles both
  # "seen for the first time" and "seen again" with one call.
  defp track_unmapped_market(state, quote_) do
    if is_nil(MarketMap.to_stat_type(quote_.market)) do
      %{state | unmapped_markets: Map.update(state.unmapped_markets, quote_.market, 1, &(&1 + 1))}
    else
      state
    end
  end
end
