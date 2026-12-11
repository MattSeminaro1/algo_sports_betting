defmodule BoardLive.Recommendations.Flash do
  @moduledoc """
  Promotional lines, which no book quotes and the matcher therefore never sees.

  THE GAP THIS CLOSES, measured by diffing the two pushes on one board:
  batch_pickem's top play was +53% EV and built on
  `Patrick Mahomes MORE 0.5 Pass Yards [FLASH]`. Elixir did not offer it, or
  anything like it, and the reason is structural rather than a ranking
  difference -- BoardLive.Matcher only emits a match when a BOOK quote arrives
  for a prop, and no sportsbook prices "pass yards 0.5". A promo line has no
  book counterpart by construction, so it could never enter the pool.

  IT IS A REAL OFFER, not corrupt data, and the distinction took checking --
  the board is full of genuinely broken 0.5 lines (see BoardLive.Consensus on
  underdog's strikeout rows). What separates them:

    * it has its own `projection_id` (15043434), distinct from the normal
      221.5 Pass Yards projection (14865267). PrizePicks issued it as a
      SEPARATE offer, not as a corrupted copy of the real one
    * `is_promo = 1` and `flash_line` is set alongside the original `line`
    * `wager_sides = 'over'` -- over-only, which is exactly the shape of a
      promotional leg and not how an ordinary prop is listed

  PRICED BY ASSUMPTION, AND SAID SO. 0.75 is batch_pickem/daily.py's
  FLASH_DEFAULT_PROB, the flat number it uses for flash legs it cannot model,
  and it is deliberately conservative: a starting quarterback clears 0.5
  passing yards essentially always, so the true probability is far higher.
  Being wrong in that direction understates EV, which is the safe way to be
  wrong about a bet. Every leg from here is marked LOW confidence, because a
  guess is not a measurement however reasonable it looks.

  SINGLE-USE. PrizePicks allows one discounted entry, so the shortlist's
  de-duplication already refuses to spend the same flash leg twice.
  """

  alias BoardLive.Board

  # batch_pickem/daily.py's FLASH_DEFAULT_PROB. Restated because the two
  # runtimes cannot import each other, and pinned by a test that fails if they
  # drift apart.
  @default_prob 0.75
  def default_prob, do: @default_prob

  @doc """
  Flash legs currently on the board, in BoardLive.Correlation's leg shape so
  they drop straight into the same ranking as everything else.

  Only pre-game rows: a promo whose game has started cannot be entered, the
  same rule BoardLive.Recommendations.Shortlist applies to every other leg.
  """
  def legs(rows \\ nil) do
    (rows || Board.all_rows())
    |> Enum.filter(&flash?/1)
    |> Enum.map(&to_leg/1)
    |> Enum.reject(&is_nil/1)
  end

  defp flash?(row) do
    Map.get(row, :flash?, false) and
      Map.get(row, :player) not in [nil, ""] and
      is_number(Map.get(row, :line_score))
  end

  defp to_leg(row) do
    secs = secs_to_game(Map.get(row, :start_time))

    # Not a leg if it cannot be entered. nil rather than a filter clause so
    # the reason sits next to the decision.
    if is_integer(secs) and secs <= 0 do
      nil
    else
      %{
        player: Map.get(row, :player),
        team: Map.get(row, :player_team),
        sport: nil,
        league: Map.get(row, :league),
        market: Map.get(row, :stat_type),
        # The DISCOUNTED number, which is the one you would bet.
        # BoardLive.Board.effective_line/1 already resolved this.
        pp_line: Map.get(row, :line_score),
        # OVER ONLY. A promo is listed over-only (`wager_sides = 'over'`), and
        # the discount exists to make the over easy -- an under on a softened
        # line is the wrong side of a deliberately generous number.
        side: "Over",
        prob: @default_prob,
        edge: @default_prob - 0.5,
        # How far the promo moved the line, on the same scale line_edge uses
        # elsewhere: the discount as a fraction of the original.
        line_edge: discount(row),
        book: nil,
        n_books: 0,
        dispersion: nil,
        rejected_books: [],
        # A GUESS IS NOT A MEASUREMENT. Even at 0.75 being conservative, this
        # is an assumed probability and must rank below corroborated legs.
        confidence: "LOW",
        tier: Map.get(row, :tier),
        flash?: true,
        secs_to_game: secs,
        lineup: :unknown,
        projection_id: Map.get(row, :projection_id)
      }
    end
  end

  defp discount(row) do
    base = Map.get(row, :base_line_score)
    line = Map.get(row, :line_score)

    if is_number(base) and is_number(line) and base > 0 and line < base do
      Float.round((base - line) / base, 4)
    else
      0.0
    end
  end

  # Same parse BoardLive.Matcher uses: ISO-8601 with an offset, straight from
  # PrizePicks. nil when absent or unparseable, which reads as "unknown" and
  # never as "already started".
  defp secs_to_game(nil), do: nil

  defp secs_to_game(start_time) when is_binary(start_time) do
    case DateTime.from_iso8601(start_time) do
      {:ok, dt, _} -> DateTime.diff(dt, DateTime.utc_now())
      _ -> nil
    end
  end

  defp secs_to_game(_), do: nil
end
