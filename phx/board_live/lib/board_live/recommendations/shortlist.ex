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

  alias BoardLive.{Correlation, ParlayBuilder}

  @sizes [2, 3]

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
    # Ranked the same way the Recommendations tab ranks, so the phone and the
    # screen never disagree about what the best play is. Before this the tab
    # led with the softest line while the push led with the biggest book edge,
    # which are different rows.
    |> Enum.max_by(&{Map.get(&1, :line_edge, 0.0), &1.edge}, fn -> nil end)
  end

  defp best_per_size([]), do: []

  defp best_per_size(matches) do
    matches
    |> ParlayBuilder.possible_parlays(sizes: @sizes)
    |> Enum.filter(&(&1.size in @sizes))
    |> Enum.group_by(& &1.size)
    |> Enum.map(fn {_size, ps} -> Enum.max_by(ps, & &1.ev) end)
    |> Enum.sort_by(& &1.size)
  end

  @doc """
  The shortlist as (title, body) for a notification.

  Plain text and narrow: this is read on a lock screen, so every line has to
  survive being truncated and still mean something.
  """
  def to_message(%{single: nil, parlays: []}) do
    {"No plays on the board", "Nothing is currently matched with an edge."}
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
      "SINGLE  #{l.player} (#{l.team})",
      "  #{l.side} #{l.pp_line} #{l.market} -- #{prob}#{softer}"
    ]
  end

  defp parlay_lines(p) do
    legs =
      p.legs
      |> Enum.map(&"    #{&1.player} #{&1.side} #{&1.pp_line} #{&1.market}")

    [
      "",
      "#{p.size}-LEG  #{mult(p.multiplier)} -- #{pct(p.ev)} EV, " <>
        "#{pct(p.joint_prob_independent)} joint"
    ] ++ legs
  end

  defp pct(nil), do: "?"
  defp pct(v) when is_number(v), do: "#{Float.round(v * 100, 1)}%"
  defp mult(nil), do: "?x"
  defp mult(v) when is_number(v), do: "#{Float.round(v * 1.0, 2)}x"
end
