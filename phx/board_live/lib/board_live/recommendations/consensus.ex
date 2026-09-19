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

  WHAT THIS CANNOT DO. With one book there is nothing to compare against, so
  a corrupt lone quote passes through -- it is marked LOW and de-rated, but
  it cannot be detected here. On the live board 574 of 1,044 props (55%)
  have exactly one book, so this is the common case, not an edge case.
  Detecting those needs the line's own history (`line_moves`), which is a
  different mechanism than cross-book agreement.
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
    by_book =
      quotes
      |> Enum.reject(&stale?/1)
      |> Enum.group_by(&Map.get(&1, :book))
      |> Enum.map(fn {_book, qs} -> Enum.max_by(qs, &at_ms/1, fn -> List.first(qs) end) end)

    lines = by_book |> Enum.map(&Map.get(&1, :book_line)) |> Enum.reject(&is_nil/1)

    # NO BOOK LINE IS NOT GROUNDS FOR DELETION. A quote with no comparable
    # number cannot be corroborated, but it is still a real matched leg --
    # dropping it here silently emptied the entire phone push for every
    # match predating the book_line field. Absence of evidence is not
    # evidence of a bad quote; it is a reason to mark it LOW and de-rate it,
    # which is what pick/3 does.
    if lines == [] do
      pick(by_book, [], nil)
    else
      median = median(lines)
      {kept, rejected} = reject_outliers(by_book, median)
      pick(kept, rejected, median)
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
    |> Map.put(:rejected_books, Enum.map(rejected, &Map.get(&1, :book)))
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
