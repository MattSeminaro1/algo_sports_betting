defmodule BoardLive.Consensus do
  @moduledoc """
  Collapses the several book quotes for ONE prop into a single trustworthy
  leg, and says how much to trust it.

  WHY THIS EXISTS. BoardLive.Matcher emits one match per (board row x book
  quote), so a prop quoted by seven books arrives as seven matches. The
  ranking that fed the phone push picked among them with
  `max_by(line_edge)` -- which is, precisely, "the book that disagrees most
  with PrizePicks". The book that disagrees most is usually the one that is
  wrong, so the selection rule actively sought out bad data and put it at
  the top of the recommendations.

  Measured on the live board 2026-09-19: of 229 props quoted by three or
  more books, 78 (34%) had their top-ranked book sitting a full point or
  more off the median. The five worst shared one signature -- `underdog`
  quoting `0.5` for pitcher strikeouts while every other book, and
  underdog's own other rows, sat at 3.5-7.5:

      Cam Schlittler  strikeouts  underdog 0.5  median 6.5  edge 11.0
      Eury Perez      strikeouts  underdog 0.5  median 5.5  edge  9.0

  The PRICES prove those lines are corrupt rather than merely soft: a real
  "over 0.5 strikeouts" for a starting pitcher is about -3000, and these
  were -159 to -278, which is 4.5-5.5 pricing. The line field was wrong; the
  odds were not. Devigged as if the line were truly 0.5 and floored against
  PrizePicks' 4.0-6.0 by monotonicity, each produced a confident UNDER --
  while six honest books clustered at 5.5-6.5 and four of them said OVER.

  SO THE RULE IS THE OPPOSITE OF WHAT IT WAS: with enough books to have an
  opinion, believe the middle, not the extreme.

  CONFIDENCE MIRRORS batch_pickem/daily.py's `_confidence`, deliberately --
  the phone push should not grade its own evidence differently from the
  batch report it is meant to be equivalent to:

    * HIGH -- 3+ books and they agree (dispersion within MAX_HIGH_DISPERSION)
    * MED  -- everything else that is priced two-sided
    * LOW  -- a single book, or a leg whose quote could not be corroborated

  Book COUNT alone is not consensus: three books within half a cent and
  three books six cents apart are different situations, and only the first
  deserves HIGH.

  A LONE QUOTE CAN STILL BE CAUGHT, just not by comparing it to other books.
  Two tests need only the quote itself, and both were found live on
  2026-09-22 by diffing this against batch_pickem:

    * ITS OWN TWO PRICES MUST FORM A MARKET. `reject_incoherent/1`.
    * ITS LINE MUST BE THE SAME QUESTION PRIZEPICKS ASKED. `same_question?/1`.

  On the live board 574 of 1,044 props (55%) have exactly one book, so this
  is the common case, not an edge case. What remains undetectable here is a
  lone quote that is coherent, on the right line, and simply wrong; that
  needs the line's own history (`line_moves`), a different mechanism.
  """

  # A QUOTE OLDER THAN THIS IS NOT PART OF A CONSENSUS. Lines move; a book
  # that priced something half an hour ago and has not spoken since is not
  # agreeing with anyone, it is just still on the list. Without this, a larger
  # match window would buy corroboration by mixing in stale numbers -- which
  # looks like more evidence and is less.
  #
  # Generous rather than tight: books genuinely go quiet on a settled line,
  # and treating quiet as disagreement would throw away the real consensus on
  # exactly the props nobody is arguing about.
  @max_quote_age_ms 30 * 60 * 1000
  def max_quote_age_ms, do: @max_quote_age_ms

  defp at_ms(q) do
    case Map.get(q, :at) do
      %DateTime{} = dt -> DateTime.to_unix(dt, :millisecond)
      _ -> 0
    end
  end

  # An undated quote is NOT stale -- fixtures, replayed archive rows and
  # anything predating the `at` field must still form a consensus. Only a
  # quote that says when it arrived can be judged on it.
  defp stale?(q) do
    case at_ms(q) do
      0 -> false
      ms -> System.os_time(:millisecond) - ms > @max_quote_age_ms
    end
  end

  # Probability points. A book whose devigged number sits further than this
  # from the consensus is not part of it. 0.03 is batch_pickem/daily.py's
  # MAX_HIGH_DISPERSION, chosen there from a real board: p50 dispersion
  # 1.50c, p90 3.57c. Restated rather than shared because the two runtimes
  # cannot import each other -- and pinned by a test that fails if they drift.
  @max_high_dispersion 0.03
  def max_high_dispersion, do: @max_high_dispersion

  # How far a book's LINE may sit from the median before it is treated as
  # quoting something else entirely. One full point: half-point disagreement
  # is ordinary market spread (the live median absolute spread was 0.62),
  # while the corrupt rows above were off by 4 to 6.
  @max_line_deviation 1.0
  def max_line_deviation, do: @max_line_deviation

  # Below this, "the median" is not a measurement. With two books there is no
  # middle -- the midpoint of a disagreement is not evidence about which side
  # is right -- so outlier rejection needs three.
  @min_books_for_rejection 3

  # A QUOTE'S OWN TWO PRICES MUST FORM A MARKET.
  #
  # Overround is implied(over) + implied(under). A real two-sided price is a
  # little above 1.0 -- that margin is the book's fee. Measured over 19,302
  # quotes in one 12h window of `line_moves`:
  #
  #     book         rows   median OR    p90   share > 1.25
  #     draftkings   2404       1.071  1.080        0.04%
  #     fanduel      1582       1.069  1.071            0%
  #     bet365        576       1.070  1.074            0%
  #     sleeper      2134       1.123  1.125            0%
  #     novig        6072       1.159  1.421           41%
  #     prophetx     3658       1.101  1.548           45%
  #
  # The split is not "exchange vs book" -- it is "quote vs no quote". novig
  # and prophetx are peer-to-peer EXCHANGES, and a resting order nobody has
  # taken is not a price. Over -111 / under -2122 (Shakira Austin, Points
  # 17.5, live 2026-09-22) sums to 1.481: the under side is an empty book,
  # not a 95% opinion.
  #
  # Devigging divides that margin out proportionally, so it blames BOTH
  # sides for one side's emptiness -- the -111 over, a coin flip, devigs to
  # 0.355, and the corresponding UNDER becomes a 38.8% edge that does not
  # exist. That entry was this app's top recommendation on the day it was
  # found, and batch_pickem never saw it only because DAILY_BOOKS does not
  # query exchanges.
  #
  # 1.25 sits in the empty space between the two populations: it removes 1
  # row in 9,572 across every traditional book and still keeps 55-59% of
  # each exchange's quotes, which are the ones with real depth on both
  # sides. It is a data-quality floor, not a verdict on any venue.
  @max_overround 1.25
  def max_overround, do: @max_overround

  # Below 1.0 one book is offering both sides at a guaranteed loss to
  # itself. That is a stale side, not a gift; 145 such rows were in the same
  # window.
  @min_overround 1.0
  def min_overround, do: @min_overround

  # A 0.5 LINE IS A DIFFERENT QUESTION, not a rung on the same ladder.
  #
  # "Over 0.5 receiving yards" is the book's TO-RECORD-A-RECEPTION market.
  # Matched against a PrizePicks line of 36.5 it reads as 36 yards of
  # softness -- the single largest fake edge on the board:
  #
  #     Jakobi Meyers  Receiving Yards  board 36.5  draftkings 0.5  edge 72.0
  #     Kenneth Walker Receiving Yards  board 22.5  draftkings 0.5  edge 44.0
  #
  # 238 such rows in one 12h window (144 NFL receiving yards, 84 MLB pitcher
  # strikeouts, 8 WNBA rebounds). This is the same failure as the corrupt
  # `underdog 0.5` strikeout lines above, but it needs no other book to
  # detect: PrizePicks itself says what the question was.
  #
  # DISPLACEMENT IN GENERAL IS NOT THE PROBLEM and must not be caught here.
  # A book at 5.5 against a PrizePicks 4.5 is a genuinely softer line, and
  # pricing that gap is what this app is for. Only the 0.5 rung is a
  # different market, and only when the board sits far enough above it
  # (>= 2.5) that no ordinary alternate line could explain the gap.
  @yes_no_line 0.5
  @yes_no_min_board_line 2.5
  def yes_no_min_board_line, do: @yes_no_min_board_line

  @doc """
  One consensus leg per prop.

  `matches` is the full match list; props are grouped by the SAME series key
  the archive uses (projection_id, falling back to player+market), so two
  games for one player never merge.

  Each returned leg is a real match -- the book nearest the consensus --
  carrying `:n_books`, `:dispersion`, `:book_line_median`, `:confidence` and
  `:rejected_books`. Returning a real match rather than a synthesised average
  keeps one source of truth for the probability maths: nothing here re-devigs
  anything.
  """
  def by_prop(matches) when is_list(matches) do
    matches
    |> Enum.group_by(&prop_key/1)
    |> Enum.map(fn {_key, quotes} -> consensus(quotes) end)
    |> Enum.reject(&is_nil/1)
  end

  @doc false
  def prop_key(m) do
    case Map.get(m, :projection_id) do
      nil -> {Map.get(m, :player), Map.get(m, :market), Map.get(m, :pp_start_time)}
      pid -> pid
    end
  end

  @doc """
  Collapse one prop's quotes. nil when there is nothing usable.
  """
  def consensus([]), do: nil

  def consensus(quotes) do
    # One quote per book before anything is counted, NEWEST first. The same
    # book re-arrives constantly; counting its repeats as corroboration would
    # manufacture a consensus out of a single opinion, which is the exact
    # failure this module exists to prevent, just from the other direction.
    #
    # Keeping only the newest per book is also what lets the caller hold a
    # large window safely: more matches means more BOOKS, not older numbers.
    # QUALITY FIRST, BEFORE THE BOOKS ARE COUNTED. A quote that is not a
    # price must not contribute corroboration either -- two exchanges with
    # empty under sides would otherwise read as agreement and promote the
    # prop from LOW to MED on no evidence at all.
    #
    # A book whose newest quote fails but which also has an older, coherent
    # one still speaks through that older quote: staleness is already
    # filtered above, so what survives is in-window either way.
    {usable, unusable} =
      quotes
      |> Enum.reject(&stale?/1)
      |> Enum.split_with(&(coherent?(&1) and same_question?(&1)))

    by_book =
      usable
      |> Enum.group_by(&Map.get(&1, :book))
      |> Enum.map(fn {_book, qs} -> Enum.max_by(qs, &at_ms/1, fn -> List.first(qs) end) end)

    # Named, not silently dropped. These reach `:rejected_books` alongside
    # the line outliers so the dashboard can show what was thrown away --
    # a quote vanishing without a trace is how the 0.5 lines survived as
    # long as they did.
    quality_rejects =
      unusable
      |> Enum.map(&Map.get(&1, :book))
      |> Enum.uniq()
      |> Enum.reject(&(&1 in Enum.map(by_book, fn q -> Map.get(q, :book) end)))

    lines = by_book |> Enum.map(&Map.get(&1, :book_line)) |> Enum.reject(&is_nil/1)

    # NO BOOK LINE IS NOT GROUNDS FOR DELETION. A quote with no comparable
    # number cannot be corroborated, but it is still a real matched leg --
    # dropping it here silently emptied the entire phone push for every
    # match predating the book_line field. Absence of evidence is not
    # evidence of a bad quote; it is a reason to mark it LOW and de-rate it,
    # which is what pick/3 does.
    if lines == [] do
      pick(by_book, quality_rejects, nil)
    else
      median = median(lines)
      {kept, rejected} = reject_outliers(by_book, median)
      pick(kept, Enum.map(rejected, &Map.get(&1, :book)) ++ quality_rejects, median)
    end
  end

  @doc """
  Whether a quote's own two prices form a market -- see @max_overround.

  A quote MISSING a price is not incoherent, it is unmeasured, and passes.
  Absence of evidence is not evidence of a bad quote; that quote reaches
  `pick/3` with no comparable number and is marked LOW there, which is the
  same treatment a missing book_line already gets.
  """
  def coherent?(q) do
    case {implied(Map.get(q, :over_american)), implied(Map.get(q, :under_american))} do
      {o, u} when is_number(o) and is_number(u) ->
        sum = o + u
        sum >= @min_overround and sum <= @max_overround

      _ ->
        true
    end
  end

  # American odds -> implied probability, vig included.
  defp implied(n) when is_number(n) and n > 0, do: 100.0 / (n + 100.0)
  defp implied(n) when is_number(n) and n < 0, do: -n / (-n + 100.0)
  defp implied(_), do: nil

  @doc """
  Whether the book priced the same question PrizePicks asked -- see
  @yes_no_line.

  True whenever either line is unknown: this can only reject on evidence it
  actually has.
  """
  def same_question?(q) do
    case {Map.get(q, :book_line), Map.get(q, :pp_line)} do
      {book, pp} when is_number(book) and is_number(pp) ->
        not (book == @yes_no_line and pp >= @yes_no_min_board_line)

      _ ->
        true
    end
  end

  defp reject_outliers(by_book, median) do
    if length(by_book) < @min_books_for_rejection do
      {by_book, []}
    else
      Enum.split_with(by_book, fn q ->
        case Map.get(q, :book_line) do
          nil -> false
          line -> abs(line - median) <= @max_line_deviation
        end
      end)
    end
  end

  defp pick([], _rejected, _median), do: nil

  defp pick(kept, rejected, median) do
    # The kept book NEAREST the consensus line. Not the best price among
    # them: "best price" is how the outlier won in the first place, and at
    # this point every survivor already agrees on the number.
    rep =
      if median do
        Enum.min_by(kept, fn q -> abs((Map.get(q, :book_line) || median) - median) end)
      else
        List.first(kept)
      end

    probs = kept |> Enum.map(&prob_of/1) |> Enum.reject(&is_nil/1)
    dispersion = if length(probs) > 1, do: Enum.max(probs) - Enum.min(probs)

    rep
    |> Map.put(:n_books, length(kept))
    |> Map.put(:book_line_median, median)
    |> Map.put(:dispersion, dispersion)
    |> Map.put(:rejected_books, rejected)
    |> then(&Map.put(&1, :confidence, confidence(&1)))
  end

  # The PrizePicks-side probability, which is what every EV downstream uses.
  # Falling back to the book's own over/under keeps legs that predate
  # put_pp_view/5 usable, exactly as BoardLive.Correlation does.
  defp prob_of(q) do
    Map.get(q, :pp_prob_floor) ||
      case {Map.get(q, :fair_prob_over), Map.get(q, :fair_prob_under)} do
        {nil, _} -> nil
        {o, u} -> max(o, u || 0.0)
      end
  end

  @doc """
  HIGH / MED / LOW for an already-aggregated leg.

  Mirrors batch_pickem/daily.py's `_confidence`. `dispersion` of nil means
  unmeasurable (a single book), which is not itself evidence of disagreement
  -- but a lone book is not corroboration either, so it lands at LOW on the
  book count rather than being punished twice.
  """
  def confidence(%{n_books: n, dispersion: d}) do
    cond do
      n >= @min_books_for_rejection and is_number(d) and d <= @max_high_dispersion -> "HIGH"
      n >= @min_books_for_rejection -> "MED"
      n >= 2 -> "MED"
      true -> "LOW"
    end
  end

  # Ranking weights, matching batch_pickem/daily.py's _CONF_WEIGHT exactly.
  # Gentle on purpose: a much larger EV can still outrank a safer one, but a
  # shaky +56% no longer automatically beats a solid +33%.
  @conf_weight %{"HIGH" => 1.0, "MED" => 0.72, "LOW" => 0.45}

  @doc "EV de-rated by how much the evidence behind it is worth."
  def trust_weight(confidence), do: Map.get(@conf_weight, confidence, 0.45)

  def conf_weights, do: @conf_weight

  @doc false
  def median([]), do: nil

  def median(values) do
    sorted = Enum.sort(values)
    n = length(sorted)
    mid = div(n, 2)

    if rem(n, 2) == 1 do
      Enum.at(sorted, mid)
    else
      (Enum.at(sorted, mid - 1) + Enum.at(sorted, mid)) / 2
    end
  end
end
