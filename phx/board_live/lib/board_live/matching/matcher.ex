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
         by_period <- Enum.reject(by_stat, &period_league?/1),
         candidates when candidates != [] <- Enum.filter(by_period, &(&1.tier in tiers)),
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
        # FLASH SALES REPLACE THE LINE, they do not annotate it -- a real row
        # carried 57.5 discounted to 34.5. pp_line above is already the
        # bettable number (BoardLive.Board.effective_line/1); this records what
        # it was discounted FROM, which is what makes the discount measurable
        # later rather than merely flagged.
        pp_flash: Map.get(row, :flash?, false),
        pp_base_line: Map.get(row, :base_line_score),
        # SECONDS UNTIL FIRST PITCH/KICKOFF, negative once underway.
        #
        # Written into every archived match so the data lake can answer "how do
        # lines move as game time approaches" on its own. Without it that
        # question needs a join to the games table -- which only covers MLB --
        # so for NFL, CFB and everything else it was simply unanswerable.
        # Stamped at match time, which is the moment the quote was true.
        secs_to_game: secs_to_game(Map.get(row, :start_time)),
        pp_start_time: Map.get(row, :start_time),
        # WHAT MAKES THE ARCHIVE ANSWERABLE. Every row already recorded how the
        # lines moved; these are what let that be joined to what HAPPENED.
        #
        # projection_id is PrizePicks' own key and appears on 100% of
        # graded_legs, so `archive -> result` is one exact join rather than a
        # fuzzy match on player name and market string. player_id and stat_key
        # reach outcomes and players the same way. All three were already in
        # board.db; nothing here had been carrying them forward.
        projection_id: Map.get(row, :projection_id),
        player_id: Map.get(row, :player_id),
        stat_key: Map.get(row, :stat_key),
        line_match: row.line_score == quote_.line,
        # THE PRICES THE PROBABILITY CAME FROM. fair_prob_over is a derived
        # number: devig(over_american, under_american). Keeping only the
        # derivation and discarding its inputs makes every later question
        # about HOW it was derived unanswerable -- which vig the book was
        # charging, whether a re-devig with a different method agrees, whether
        # a suspicious probability came from a suspicious price. They cost two
        # integers a row.
        over_american: quote_.over_american,
        under_american: quote_.under_american,
        # `scrape` (the 17:00 batch, whole board) or `live` (extension and
        # websocket deltas). Whether a line was seen by the sweep or only
        # while something was watching it changes what its absence means.
        board_source: Map.get(row, :board_source),
        fair_prob_over: Float.round(p_over, 4),
        fair_prob_under: Float.round(p_under, 4),
        at: DateTime.utc_now()
      }
      |> put_pp_view(row.line_score, quote_.line, p_over, p_under)
      |> reject_untakeable_side(row)
    else
      _ -> nil
    end
  end

  @doc """
  Drop a match whose chosen side PrizePicks will not take.

  THE BUG THIS CLOSES, reported 2026-09-30 as "it told me to bet the under on a
  demon, which is obvious and not valid". It was not a ranking quirk; it was
  structural, and the two halves compounded:

    * `put_pp_view` takes the UNDER whenever PrizePicks' line sits above the
      book's, because that is where the value is.
    * A DEMON line is set above the true line by design. So the under is always
      the value side on a demon, the displacement is the largest on the board so
      it ranks top -- and PrizePicks offers ONLY THE OVER on 16,111 of its 21,267
      demon rows.

  So the logic that found an edge was the logic that found unplaceable bets, and
  it promoted them. Same shape as `max_by(line_edge)` maximising reported edge by
  selecting the worst-quality book: a metric moved without reality moving.

  THE TIER FILTER DOES NOT CLOSE IT, which is why this check is separate and not
  a widening of that one. 1,061 STANDARD rows are over-only, and a line can be
  RE-TIERED after it was matched: projection 15331682 (Drew Doughty, shots on
  goal 1.5) was standard when matched and is a demon now, so `line_moves` holds
  `tier=standard` while the board holds `demon, over`.

  REJECTED, NOT FLIPPED. If the under is the value side then the over is a bet
  the model believes is bad, so offering it instead would be recommending a
  negative-EV leg to avoid an empty slot. An unplaceable match is worth less than
  no match.

  A MISSING `wager_sides` IS KEPT. 1,873 standard rows have it NULL -- the field
  is absent from some capture paths, not false -- and dropping those would throw
  away a third of the standard board to avoid an error nobody has observed there.
  """
  def reject_untakeable_side(nil, _row), do: nil

  def reject_untakeable_side(match, row) do
    takeable = Map.get(row, :wager_sides)
    side = Map.get(match, :pp_side)

    cond do
      # Not captured: keep it. See the moduledoc note above.
      takeable in [nil, "", "under_or_over"] -> match
      side == "Over" and takeable == "over" -> match
      side == "Under" and takeable == "under" -> match
      true -> nil
    end
  end

  # nil rather than a guess when the timestamp is missing or unparseable: a
  # wrong countdown would quietly corrupt exactly the backtest this exists to
  # enable, and "unknown" is a usable answer where "0" is not.
  # A FIRST-QUARTER LINE IS NOT A SOFT FULL-GAME LINE, and treating it as one
  # produced the largest apparent edges on the whole board.
  #
  # PrizePicks lists period markets as their own leagues -- NFL1H, NFL1Q,
  # NFL2H, CFB1H -- while the stat name stays "Receptions". The market map
  # keys on the stat alone, so a first-QUARTER prop matched happily against a
  # book quoting the FULL GAME:
  #
  #     Malik Washington  NFL1Q receptions  pp 0.5  vs  book 3.5
  #     (caesars, draftkings, fanduel, hardrock, sleeper, underdog -- all 3.5)
  #
  # The line_edge came out 0.857, the biggest on the board, and monotonicity
  # then "floored" P(over 0.5 in one quarter) at P(over 3.5 across four) --
  # a comparison between two different quantities, so the floor guarantees
  # nothing at all. These ranked FIRST precisely because the mismatch is
  # largest, and one of them suppressed an entire push earlier today.
  #
  # batch_pickem is immune by omission: NFL1H and NFL1Q are simply absent from
  # its LEAGUES map, so it never prices them. This is the same decision made
  # explicitly. Pricing them properly needs period-aware book quotes (the feed
  # does carry a `period` field), which is a real feature rather than a guard.
  #
  # WIDENED 2026-09-29, TWICE, in the same change that subscribed
  # icehockey_nhl -- because both new holes are holes that subscription itself
  # would have opened. The original `\d(H|Q)$` was written against a board on
  # which NFL and CFB were the only streamed leagues with period markets, and
  # it encodes "period" as the two suffix letters those two happened to use.
  #
  # 1. `P` -- HOCKEY NUMBERS ITS PERIODS, and PrizePicks spells them NHL1P and
  #    NHL2P. Measured on tonight's board: 247 NHL1P rows and 2 NHL2P, and
  #    their stat names are BYTE-IDENTICAL to the full-game NHL ones --
  #    "Shots On Goal" (105), "Points" (67), "Goals" (39), "Goalie Saves"
  #    (36). Not merely similar: the same strings MarketMap now maps. So
  #    subscribing NHL with the old regex would have reintroduced exactly the
  #    Malik Washington bug above, in a new sport, on the same day the fix for
  #    it was being relied on elsewhere.
  #
  # 2. `SZN` -- SEASON-LONG LINES, the same units bug pointing the other way
  #    and considerably further. PrizePicks lists whole-season totals as their
  #    own leagues (NHLSZN, NFLSZN, NBASZN), and their stat names collide too:
  #    NHLSZN carries "Points" at lines from 57.5 to 128.5 and "Goals" from
  #    7.5 to 45.5, against a single-game book quote of 0.5 or 1.5.
  #
  #    Enum.min_by on |line_score - quote.line| below hides this whenever the
  #    same player ALSO has a full-game row for the stat -- the full-game line
  #    is always nearer -- which is why it has never been seen. It stops
  #    hiding it the moment a player has the season row and not the game row:
  #    22 of NHLSZN's 45 "Points" rows and 36 of its 72 "Goals" rows have no
  #    full-game sibling on tonight's board. 156 of NHLSZN's 175 rows are
  #    `standard`, so @default_tiers does not screen them either.
  #
  #    NFLSZN is the same shape and is streamed TODAY (10 "Receiving Yards",
  #    6 "Pass TDs" at 19.5-29.5, 4 "Pass Yards" at 3499.5-3999.5) -- it has
  #    simply never bitten because all 47 of its rows are demon or goblin and
  #    @default_tiers admits neither. That is luck, not a guard, and it is one
  #    tier-filter click from being untrue.
  #
  # The name stays `period_league?` -- callers and the existing test file both
  # use it -- but what it means is now "this row's league measures a DIFFERENT
  # SPAN of the game than a full-game book quote", which is the property the
  # single call site in match/3 actually needs. Mapping any of these to book
  # quotes properly is period-aware (or season-aware) PRICING, still out of
  # scope and still deliberately not attempted.
  @period_leagues ~r/(\d[HQP]|SZN)$/
  @doc false
  def period_league?(row) do
    case Map.get(row, :league) do
      l when is_binary(l) -> Regex.match?(@period_leagues, l)
      _ -> false
    end
  end

  defp secs_to_game(nil), do: nil

  defp secs_to_game(iso) when is_binary(iso) do
    case DateTime.from_iso8601(iso) do
      {:ok, start, _offset} -> DateTime.diff(start, DateTime.utc_now(), :second)
      _ -> nil
    end
  end

  defp secs_to_game(_), do: nil

  @doc false
  # WHAT THE PRIZEPICKS LINE ITSELF IMPLIES -- the half this used to throw away.
  #
  # Enum.min_by above pairs a quote with the CLOSEST PrizePicks line, and 45.5%
  # of real matches are not the same number (measured 2026-09-17 over 249,559
  # matches: 28% differ by 1.0, and the tail reaches 180 yards). Until now the
  # match carried the book's probability and nothing said which line it
  # belonged to, so the UI showed "Over, 58%" against a PrizePicks line the 58%
  # was never about.
  #
  # A displaced line is not noise, though. It is the most useful thing on the
  # board, and it can be priced WITHOUT a distribution model, because
  # P(X > line) is monotonically decreasing in `line`:
  #
  #   PP line BELOW the book's  -> over is EASIER  -> P(over pp) >= p_over
  #   PP line ABOVE the book's  -> under is EASIER -> P(under pp) >= p_under
  #
  # So `pp_prob_floor` is a genuine lower bound, not an estimate: books say 52%
  # to clear 40, PrizePicks offers 20, therefore clearing 20 is AT LEAST 52%
  # and realistically far more. No assumption about the shape of anything.
  #
  # What this deliberately does NOT do is turn that bound into a point
  # estimate. That needs a distribution and a per-market spread, and a number
  # like "91%" invented from an assumption would read exactly like the
  # measured ones next to it. batch_pickem/distribution.py already fits real
  # models from game logs; the right way to add a point estimate later is to
  # calibrate against graded outcomes in the archive, not to guess here.
  def put_pp_view(match, pp_line, book_line, p_over, p_under)
      when is_number(pp_line) and is_number(book_line) do
    {side, floor, displacement} =
      cond do
        pp_line < book_line -> {"Over", p_over, book_line - pp_line}
        pp_line > book_line -> {"Under", p_under, pp_line - book_line}
        p_over >= p_under -> {"Over", p_over, 0.0}
        true -> {"Under", p_under, 0.0}
      end

    match
    |> Map.put(:pp_side, side)
    |> Map.put(:pp_prob_floor, Float.round(floor, 4))
    # Relative, because raw units do not compare across markets: 1.0 of a hits
    # line is enormous and 1.0 of a passing-yards line is nothing.
    |> Map.put(:line_edge, relative(displacement, book_line))
  end

  def put_pp_view(match, _pp, _book, _o, _u), do: match

  defp relative(_displacement, book_line) when book_line in [0, 0.0], do: 0.0
  defp relative(displacement, book_line), do: Float.round(displacement / abs(book_line), 4)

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
