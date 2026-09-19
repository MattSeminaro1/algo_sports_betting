defmodule BoardLive.Recommendations.Shortlist do
  @moduledoc """
  The three plays worth sending to a phone: the best single leg, the best
  2-leg Power parlay and the best 3-leg.

  One per size on purpose. The Recommendations tab shows five per size because
  you are sitting in front of it and can compare; a push is read on a lock
  screen, and a list you have to scroll is a list you act on badly. Three rungs
  of risk, best of each, and the numbers needed to sanity-check them.

  BUILT FROM WHAT THE TAB ALREADY SHOWS -- BoardLive.ParlayBuilder for the
  parlays and BoardLive.Correlation.best_leg_per_player/1 for the singles, not
  a second ranking that could disagree with the screen. A push that recommends
  something the dashboard does not show is a bug that is very hard to notice.

  WHAT THIS DOES NOT INCLUDE, and it is deliberate: same-team correlated pairs.
  BoardLive.Correlation surfaces those as a SIGNAL, and every EV number in this
  app assumes independent legs -- an assumption that is roughly fine across
  different games and plainly wrong inside one. Pushing a same-game stack
  priced as if independent would overstate its EV in the confident direction,
  which is the worst direction. See BoardLive.ParlayBuilder's moduledoc.
  """

  alias BoardLive.{Consensus, Correlation, ParlayBuilder}

  @sizes [2, 3]

  # NOTHING IS BETTER THAN A LOSING BET.
  #
  # This pushed "Best play: -15.5% EV" with a 47.4% single, because it ranked
  # what was available and sent the top of the list regardless of whether the
  # top was worth having. On a quiet board -- between slates, or before
  # lineups fill in -- the best available play is routinely a bad one, and a
  # notification saying "Best play" is read as a recommendation, not as a
  # ranking.
  #
  # batch_pickem/daily.py has the same floor and an explicit
  # _no_plays_diagnosis for when nothing clears it. "Nothing worth betting" is
  # a real and useful answer; the push now gives it.
  @min_single_prob 0.50
  @min_parlay_ev 0.0

  @doc """
  `%{single: leg | nil, parlays: [parlay], generated_at: DateTime}`.

  Empty lists rather than an error when the board is thin: "nothing worth
  sending" is a real answer and the caller says so, rather than pushing an
  empty notification.
  """
  def build(matches) when is_list(matches) do
    %{
      single: best_single(matches),
      parlays: best_per_size(matches),
      generated_at: DateTime.utc_now()
    }
  end

  defp best_single([]), do: nil

  defp best_single(matches) do
    matches
    |> Correlation.best_leg_per_player()
    |> playable()
    # Ranked the same way the Recommendations tab ranks, so the phone and the
    # screen never disagree about what the best play is. Before this the tab
    # led with the softest line while the push led with the biggest book edge,
    # which are different rows.
    #
    # Trust now breaks the tie before edge does, so a corroborated leg leads
    # over an equally-displaced lone quote. See BoardLive.Consensus.
    # FILTER, THEN SELECT -- and the order is the whole thing.
    #
    # This applied the floor AFTER max_by, so it picked the single softest
    # line on the board and then discarded it if that one leg happened to
    # sit under a coinflip -- returning NOTHING while 207 other legs cleared
    # the bar. Pressing the push button answered "only a coinflip" on a board
    # with 45% of its legs above one.
    |> Enum.filter(&worth_betting?/1)
    |> Enum.max_by(&{Map.get(&1, :line_edge, 0.0), trust(&1), &1.edge}, fn -> nil end)
  end

  # A leg whose probability is under even money is a losing bet however soft
  # the line looks.
  #
  # `prob` is a FLOOR when the lines differ, so this is deliberately strict:
  # a leg is kept only if it clears a coinflip on the number we can actually
  # defend, never on the higher one monotonicity implies but cannot pin down.
  # Malik Washington Over 0.5 Receptions floors at 0.4694 against a book line
  # of 3.5 -- his true chance of one catch is far higher, but this app cannot
  # say how much higher, and a push is not the place to bet on an inference.
  # The leg immediately behind it (David Njoku, floor 0.5548, line 80% softer)
  # is both defensible AND heavily displaced, which is the better
  # recommendation anyway.
  defp worth_betting?(leg), do: (Map.get(leg, :prob) || 0.0) > @min_single_prob

  defp trust(leg), do: Consensus.trust_weight(Map.get(leg, :confidence, "LOW"))

  @doc false
  # KNOWN SCRATCHES DO NOT GET PUSHED AT ALL. On screen an unconfirmed leg is
  # worth showing with a warning, because you can look at it and decide. On a
  # lock screen it is a recommendation, and recommending a player who is not
  # in tonight's posted lineup is recommending a void.
  #
  # :unconfirmed is only ever set where lineups are actually published and the
  # player is absent from them -- never for a league with no feed, and never
  # before the day's lineups post. So this drops known scratches and nothing
  # else. Filtered rather than de-rated: there is no edge large enough to make
  # a leg that cannot be graded worth taking.
  def playable(legs) do
    Enum.reject(legs, &(Map.get(&1, :lineup) == :unconfirmed))
  end

  defp best_per_size([]), do: []

  defp best_per_size(matches) do
    matches
    |> ParlayBuilder.possible_parlays(sizes: @sizes)
    |> Enum.filter(&(&1.size in @sizes))
    # One scratched leg voids the whole entry, so a parlay is dropped if ANY
    # of its legs is a known scratch -- the same reason the single is.
    |> Enum.reject(&Enum.any?(&1.legs, fn l -> Map.get(l, :lineup) == :unconfirmed end))
    # Same ordering as the single: the floor decides who is ELIGIBLE, then
    # trust-adjusted EV decides who wins. Maxing first would let a parlay with
    # the best ranked_ev but negative raw EV knock out a positive-EV one and
    # then be dropped itself, leaving that size empty for no reason.
    #
    # The floor is on RAW ev, not the trust-adjusted one: de-rating decides
    # what ranks above what, but whether a bet is +EV at all is a fact about
    # the bet, not about how sure we are of it.
    |> Enum.filter(&((&1.ev || -1.0) > @min_parlay_ev))
    |> Enum.group_by(& &1.size)
    |> Enum.map(fn {_size, ps} -> Enum.max_by(ps, &(&1.ranked_ev || &1.ev)) end)
    |> Enum.sort_by(& &1.size)
  end

  @doc """
  The shortlist as (title, body) for a notification.

  Plain text and narrow: this is read on a lock screen, so every line has to
  survive being truncated and still mean something.
  """
  def to_message(%{single: nil, parlays: []}) do
    {"No plays worth sending",
     "Nothing on the board currently clears a coinflip after devigging.
" <>
       "That is a real answer, not a failure: on a quiet board the best
" <>
       "available play is routinely a losing one."}
  end

  def to_message(%{single: single, parlays: parlays}) do
    lines =
      [single_line(single) | Enum.map(parlays, &parlay_lines/1)]
      |> List.flatten()
      |> Enum.reject(&is_nil/1)

    # THE CAVEAT TRAVELS WITH THE NUMBERS. Every EV here multiplies each leg's
    # own devigged probability, so it assumes the legs are independent and is
    # not a measured joint rate. On screen that warning sits in the tab; in a
    # push there is no surrounding page to carry it, and an EV with no caveat
    # reads as a promise.
    body =
      (lines ++
         [
           "",
           "EV assumes independent legs (not a measured joint rate).",
           ">= means the PrizePicks line is softer than the book's, so the",
           "true probability is at least that and likely higher.",
           "Lines move -- re-check before entering."
         ])
      |> Enum.join("\n")

    {title(single, parlays), body}
  end

  defp title(nil, [best | _]), do: "Best play: #{pct(best.ev)} EV #{best.size}-leg"
  defp title(single, _), do: "Best play: #{single.player} #{single.side} #{single.pp_line}"

  defp single_line(nil), do: nil

  defp single_line(l) do
    # ">= 52%", not "52% fair", whenever the PrizePicks line differs from the
    # book's. The number IS a floor there (see Matcher.put_pp_view/5), and a
    # push has no surrounding page to explain that -- "52% fair" on a lock
    # screen reads as a measurement of the line being offered.
    soft = Map.get(l, :line_edge, 0.0)
    prob = if soft > 0, do: ">=#{pct(l.prob)}", else: "#{pct(l.prob)} fair"
    softer = if soft > 0, do: "  (PP line #{pct(soft)} softer)", else: ""

    [
      "SINGLE  #{l.player} (#{l.team})#{flash_tag(l)}",
      "  #{l.side} #{l.pp_line} #{l.market} -- #{prob}#{softer}",
      "  #{evidence(l)}"
    ]
  end

  # HOW MANY BOOKS STAND BEHIND THIS, on the notification itself. A push has
  # no surrounding page, so "62%" with nothing beside it reads as a
  # measurement whether one book said it or seven agreed. The line that got
  # this app into trouble -- underdog alone quoting 0.5 for a pitcher's
  # strikeouts -- would now print "1 book (LOW)" instead of passing as fact.
  defp evidence(l) do
    n = Map.get(l, :n_books, 1)
    conf = Map.get(l, :confidence, "LOW")
    books = if n == 1, do: "1 book", else: "#{n} books"
    rejected = Map.get(l, :rejected_books, [])

    dropped =
      if rejected == [],
        do: "",
        else: "  [ignored #{Enum.join(rejected, ", ")} -- off consensus]"

    "#{conf} -- #{books}#{tier_tag(l)}#{lineup_tag(l)}#{dropped}"
  end

  # A SCRATCHED PLAYER IS NOT A BAD BET, IT IS NOT A BET. The leg voids and
  # the entry re-prices a size down -- a different outcome from the one the
  # EV above describes. Only MLB can say this; :unknown (every other league,
  # and MLB before lineups post) prints nothing rather than implying either
  # answer.
  defp lineup_tag(l) do
    case Map.get(l, :lineup) do
      :unconfirmed -> ", NOT IN LINEUP"
      _ -> ""
    end
  end

  # A flash line is SINGLE-USE: PrizePicks allows one discounted entry, so
  # two flash legs in one push is a play that cannot be placed twice.
  defp flash_tag(l), do: if(Map.get(l, :flash?), do: "  [FLASH]", else: "")

  defp tier_tag(l) do
    case Map.get(l, :tier) do
      nil -> ""
      "standard" -> ""
      tier -> ", #{tier}"
    end
  end

  defp parlay_lines(p) do
    legs =
      p.legs
      |> Enum.map(&"    #{&1.player} #{&1.side} #{&1.pp_line} #{&1.market}")

    [
      "",
      "#{p.size}-LEG  #{mult(p.multiplier)} -- #{pct(p.ev)} EV, " <>
        "#{pct(p.joint_prob_independent)} joint",
      # BREAKEVEN IS THE CHECKABLE NUMBER. The multiplier shown in the app at
      # entry time is not always the one priced here (see shared/payoutaudit),
      # so the actionable instruction is "verify the app pays at least this",
      # which is exactly how the batch report words it.
      "  need #{pct(p.breakeven_prob)} per-leg to break even" <>
        " -- verify app pays >= #{mult(p.multiplier)}",
      "  #{Map.get(p, :confidence, "LOW")} confidence (weakest leg)" <>
        concentration(p)
    ] ++ legs
  end

  # Two legs on one player are not independent, so the joint above overstates
  # the entry. Named rather than silently dropped: it can still be the right
  # bet, but not at the EV printed next to it.
  defp concentration(p) do
    case Map.get(p, :concentrated_players, []) do
      [] -> ""
      players -> "  [!] same player twice: #{Enum.join(players, ", ")}"
    end
  end

  defp pct(nil), do: "?"
  defp pct(v) when is_number(v), do: "#{Float.round(v * 100, 1)}%"
  defp mult(nil), do: "?x"
  defp mult(v) when is_number(v), do: "#{Float.round(v * 1.0, 2)}x"
end
