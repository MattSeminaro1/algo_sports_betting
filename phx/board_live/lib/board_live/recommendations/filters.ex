defmodule BoardLive.Recommendations.Filters do
  @moduledoc """
  The three narrowings the Recommendations tab can apply, and what each one
  means.

  ALL THREE ARE OFF BY DEFAULT, and that is load-bearing rather than a
  convenience. An unfiltered board is the honest one: every bound here throws
  away real plays, so a filter left on by accident quietly shrinks what the
  push can find and looks identical to a quiet slate. `default/0` is
  `%{to_game: :any, legs: :any, correlation: :any}` and `active?/1` exists so
  the UI can say out loud when it is no longer showing everything.

    * `:to_game`     -- an hour cap on how far out a leg's game may be.
                        Narrows BoardLive.Recommendations.Shortlist's
                        @max_hours_ahead (24h); it can never widen it.
    * `:legs`        -- entry size, 2 or 3. Narrows Shortlist's @sizes.
    * `:correlation` -- whether an entry must contain a measured correlated
                        pair, must contain none, or either.

  THESE FILTER, THEY DO NOT REPRICE. `:correlation` decides which entries are
  SHOWN; it never changes an EV. The measured lift from
  BoardLive.Recommendations.Correlations is always applied to the entries that
  survive, because a switch that changes a displayed number depending on a
  dropdown is a switch that makes the app lie about the same bet twice. What
  varies is the selection, not the arithmetic.

  WHY A CAP AND NOT A WINDOW. `:to_game` is "within N hours", not "between M
  and N": the question a cap answers is "what can I bet on before I go to
  bed", which is the one actually asked. A lower bound is already handled --
  a leg whose game has started is dropped unconditionally by Shortlist, filter
  or no filter.
  """

  # 48 WAS HERE AND IS GONE (2026-10-12). Shortlist's @max_hours_ahead caps
  # the recommender at 24 hours, so "within 48h" could only ever return what
  # "within 24h" already does -- a dropdown entry that promises a wider view
  # than the recommender will produce. 24 is kept because it is the cap, and a
  # user asking for the whole horizon should have a name for it.
  @hours [3, 6, 12, 24]
  def hour_choices, do: @hours

  @sizes [2, 3]
  def size_choices, do: @sizes

  @correlations [:any, :correlated, :independent]
  def correlation_choices, do: @correlations

  @default %{to_game: :any, legs: :any, correlation: :any}

  @doc "Nothing narrowed -- what the tab loads with."
  def default, do: @default

  @doc "True once this would show less than the whole board."
  def active?(f), do: f != @default

  @doc """
  Update one key from a UI string. An unrecognised value falls back to `:any`
  rather than raising: a filter is a view, and a bad one should widen to
  everything, never blank the tab or crash the LiveView.
  """
  def put(filters, "to_game", value), do: Map.put(filters, :to_game, parse_hours(value))
  def put(filters, "legs", value), do: Map.put(filters, :legs, parse_size(value))

  def put(filters, "correlation", value),
    do: Map.put(filters, :correlation, parse_correlation(value))

  def put(filters, _key, _value), do: filters

  @doc """
  Build from a form's params -- the three `<select>` values submitted
  together.

  STARTS FROM `default/0`, not from the current filters, because a change
  event carries EVERY select in the form, so the params are the complete
  state rather than a delta. Merging into the previous value instead would
  make a key that vanished from the form (a select removed, a malformed post)
  silently keep its old setting, which is the one failure mode this whole
  module is written to avoid: a narrowing nobody chose and nobody can see.

  Unknown keys -- `_target`, `_csrf_token`, anything else the form carries --
  are ignored by `put/3`.
  """
  def from_params(params) when is_map(params) do
    Enum.reduce(~w(to_game legs correlation), default(), fn key, acc ->
      case Map.fetch(params, key) do
        {:ok, value} -> put(acc, key, value)
        :error -> acc
      end
    end)
  end

  @doc """
  The `{value, label}` pairs for one filter's dropdown, widest first.

  Lives here rather than in the template so the options and the parser can
  never disagree: every value offered is one `put/3` accepts.
  """
  def options(:to_game),
    do: [{"any", "any time"}] ++ Enum.map(@hours, &{to_string(&1), "within #{&1}h"})

  def options(:legs),
    do: [{"any", "any size"}] ++ Enum.map(@sizes, &{to_string(&1), "#{&1}-leg only"})

  def options(:correlation),
    do: [
      {"any", "any"},
      {"correlated", "correlated only"},
      {"independent", "independent only"}
    ]

  @doc "The string form of a current setting, for marking a dropdown selected."
  def value(:any), do: "any"
  def value(v) when is_integer(v), do: to_string(v)
  def value(v) when is_atom(v), do: Atom.to_string(v)

  defp parse_hours(v) do
    case Integer.parse(to_string(v)) do
      {n, ""} -> if n in @hours, do: n, else: :any
      _ -> :any
    end
  end

  defp parse_size(v) do
    case Integer.parse(to_string(v)) do
      {n, ""} -> if n in @sizes, do: n, else: :any
      _ -> :any
    end
  end

  defp parse_correlation("correlated"), do: :correlated
  defp parse_correlation("independent"), do: :independent
  defp parse_correlation(_), do: :any

  @doc """
  Sizes to build, given Shortlist's own range.

  NARROWS ONLY. `:legs` of 4 could not reach here -- `parse_size/1` rejects
  it -- but if it ever did, the answer is the unfiltered range rather than an
  empty one. A filter that can ENLARGE the entry sizes this app recommends
  would be routing around the measured results in Shortlist's @sizes, which
  are there because 4- and 6-leg entries lost money.
  """
  def sizes(%{legs: n}, allowed) when is_integer(n) do
    if n in allowed, do: n..n, else: allowed
  end

  def sizes(_filters, allowed), do: allowed

  @doc """
  Drop legs whose game is further out than the cap.

  APPLIED BEFORE ENTRIES ARE BUILT, never after. BoardLive.ParlayBuilder
  truncates to its top legs by edge before combining, so filtering the
  finished entries instead would let a dozen far-out legs consume the whole
  candidate pool and return nothing -- the same filter-then-select shape that
  produced an empty push from 268 open legs once already.

  A leg with no start time is KEPT. A missing timestamp is a gap in the data,
  not evidence about when the game is, and dropping those would shrink the
  pool for a reason unrelated to the filter.
  """
  def legs(legs, %{to_game: hours}) when is_integer(hours) do
    cap = hours * 3600

    Enum.filter(legs, fn leg ->
      case Map.get(leg, :secs_to_game) do
        s when is_number(s) -> s <= cap
        _ -> true
      end
    end)
  end

  def legs(legs, _filters), do: legs

  @doc """
  Whether a built entry survives the correlation filter.

  `correlation_boost` is 1.0 when BoardLive.Recommendations.Correlations
  found no pair it could prove shares a game -- which is most entries, since
  Shortlist draws one leg per player and BoardLive.ParlayBuilder requires two
  different teams. So `:correlated` is a genuinely narrow view, and an empty
  result from it is an answer rather than a fault.
  """
  def keep_play?(_play, %{correlation: :any}), do: true

  def keep_play?(play, %{correlation: :correlated}), do: boost(play) > 1.0

  def keep_play?(play, %{correlation: :independent}), do: boost(play) <= 1.0

  def keep_play?(_play, _filters), do: true

  defp boost(play), do: Map.get(play, :correlation_boost) || 1.0

  @doc """
  One short line naming every active narrowing, or nil when nothing is.

  Carried into the phone push. A notification that silently reflects a
  dropdown set hours ago on a laptop is unreadable -- "3 plays" means
  something different under "<= 3h, 2-leg" than it does unfiltered, and the
  message has to say which.
  """
  def describe(f) do
    parts =
      [
        case f.to_game do
          h when is_integer(h) -> "<= #{h}h to game"
          _ -> nil
        end,
        case f.legs do
          n when is_integer(n) -> "#{n}-leg only"
          _ -> nil
        end,
        case f.correlation do
          :correlated -> "correlated only"
          :independent -> "independent only"
          _ -> nil
        end
      ]
      |> Enum.reject(&is_nil/1)

    if parts == [], do: nil, else: Enum.join(parts, ", ")
  end
end
