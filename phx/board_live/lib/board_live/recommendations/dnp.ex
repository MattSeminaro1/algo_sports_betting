defmodule BoardLive.Recommendations.Dnp do
  @moduledoc """
  Whether a leg can VOID because the player never takes the field.

  A did-not-play is not a loss -- the leg refunds and the entry re-prices a
  size down -- but it wrecks a carefully built entry, and it is invisible in
  every EV number here because those all assume the bet happens.

  PORTED FROM batch_pickem/daily.py's `_DNP_LEAGUES` and `_dnp_note`, and the
  gap it closes was found by diffing the two pushes. Elixir's top entry was six
  NFL receivers, four of them priced by a single book, with no participation
  caveat anywhere on it. The batch tags every one of those `confirm active`.

  ONE BOOK IS THE SIGNAL, not merely thin evidence. daily.py records why: a
  player priced by only one book is usually a rotation or fringe player, which
  is precisely the population that does not start. That is a different concern
  from BoardLive.Consensus's -- there, a lone quote means the NUMBER cannot be
  corroborated; here it is a hint about the PLAYER.

  MLB IS DELIBERATELY ABSENT. Its legs are confirmed starters, and
  BoardLive.Lineups checks them against the posted batting order directly,
  which is a measurement rather than a warning. Adding MLB here would put a
  caveat on the one league that does not need one.
  """

  # batch_pickem/daily.py's _DNP_LEAGUES, verbatim. Written as an explicit
  # list rather than a ~w sigil because "WORLD CUP" contains a space. The two
  # runtimes cannot import each other, so a test pins them together.
  @dnp_leagues [
    "WORLD CUP",
    "SOCCER",
    "TENNIS",
    "Dota2",
    "LoL",
    "CS2",
    "VAL",
    "COD",
    "R6",
    "WNBA",
    "NFL",
    "NBA",
    "NHL"
  ]
  def dnp_leagues, do: @dnp_leagues

  # Rosters can substitute mid-series.
  @rostered ["Dota2", "LoL", "CS2", "VAL", "COD", "R6"]

  # Lineups post about an hour before kickoff, so a leg bought earlier is a
  # bet on selection as much as on performance.
  @late_lineup ["WORLD CUP", "SOCCER"]

  @doc """
  A short warning for one leg, or "" when the league confirms participation.

  Deliberately terse: this lands on a lock screen beside several other legs,
  and a sentence per leg is a wall nobody reads.
  """
  def note(league, n_books \\ nil)

  def note(nil, _), do: ""

  def note(league, n_books) do
    cond do
      league not in @dnp_leagues -> ""
      league in @late_lineup and thin?(n_books) -> "!DNP: 1-book, confirm he STARTS"
      league in @late_lineup -> "confirm in starting XI"
      league in @rostered -> "confirm not subbed"
      true -> "confirm active"
    end
  end

  defp thin?(n) when is_integer(n), do: n <= 1
  defp thin?(_), do: false
end
