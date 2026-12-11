defmodule BoardLive.Names do
  @moduledoc """
  Player-name normalization and fuzzy matching, ported from shared/names.py.

  PrizePicks and sportsbooks disagree on punctuation, accents, suffixes, and
  initials ("A.J. Puk" vs "AJ Puk", "Ronald Acuna Jr." vs "Ronald Acuna").
  This is the join key BoardLive.Matcher uses to line up a live book quote
  against a PrizePicks board row -- get it wrong and matching either misses
  real pairs or, worse, merges two different players.
  """

  @suffixes ~w(jr sr ii iii iv v)

  @doc "Lowercase, de-accent, drop punctuation and suffixes, collapse spaces."
  def normalize_name(nil), do: ""
  def normalize_name(""), do: ""

  def normalize_name(name) when is_binary(name) do
    name
    |> strip_accents()
    |> String.downcase()
    |> String.replace(".", "")
    |> String.replace("'", "")
    |> String.replace("-", " ")
    |> then(&Regex.replace(~r/[^a-z0-9 ]/u, &1, " "))
    |> String.split()
    |> Enum.reject(&(&1 in @suffixes))
    |> Enum.join(" ")
  end

  defp strip_accents(s) do
    s
    |> String.normalize(:nfd)
    |> String.replace(~r/\p{Mn}/u, "")
  end

  @doc """
  A stricter key: "first last" with any middle tokens dropped. Handles
  "Michael A. Taylor" vs "Michael Taylor" by keeping only the first and last
  token when there are 3+ tokens.
  """
  def name_key(name) do
    tokens = name |> normalize_name() |> String.split(" ", trim: true)

    case tokens do
      [] -> ""
      [single] -> single
      [_, _] -> Enum.join(tokens, " ")
      [first | rest] -> "#{first} #{List.last(rest)}"
    end
  end

  @doc "Dice coefficient on character bigrams of normalized names (0..1)."
  def similarity(a, b) do
    na = normalize_name(a)
    nb = normalize_name(b)

    cond do
      na == nb ->
        1.0

      true ->
        ba = bigrams(na)
        bb = bigrams(nb)

        if MapSet.size(ba) == 0 or MapSet.size(bb) == 0 do
          0.0
        else
          2 * MapSet.size(MapSet.intersection(ba, bb)) / (MapSet.size(ba) + MapSet.size(bb))
        end
    end
  end

  defp bigrams(s) do
    s = String.replace(s, " ", "")
    len = String.length(s)

    if len < 2 do
      MapSet.new()
    else
      0..(len - 2)
      |> Enum.map(&String.slice(s, &1, 2))
      |> MapSet.new()
    end
  end

  @doc """
  Find the candidate name most similar to `target` among `candidates` (a map
  of candidate_name => payload). Tries an exact normalized-key match first,
  then falls back to bigram similarity above `threshold`. Returns
  `{name, payload, score}` or `nil`.
  """
  def best_match(target, candidates, threshold \\ 0.82) when is_map(candidates) do
    tkey = name_key(target)

    exact =
      Enum.find(candidates, fn {cand, _payload} -> name_key(cand) == tkey end)

    case exact do
      {cand, payload} ->
        {cand, payload, 1.0}

      nil ->
        candidates
        |> Enum.map(fn {cand, payload} -> {cand, payload, similarity(target, cand)} end)
        |> Enum.max_by(fn {_, _, score} -> score end, fn -> nil end)
        |> case do
          {_, _, score} = best when score >= threshold -> best
          _ -> nil
        end
    end
  end
end
