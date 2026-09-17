defmodule BoardLive.Relay.Results do
  @moduledoc """
  The vocabulary of entry results -- a faithful, small port of
  shared/results.py, needed only for BoardLive.Relay.Store's `settled`
  computation when writing entries. shared/results.py itself imports
  nothing and has no side effects specifically so it can be duplicated
  safely across processes/languages without drift; porting it here
  keeps that same property rather than re-deriving the vocabulary.
  """

  # The ledger sweep writes "loss"/"cashout"; /v1/entries writes
  # "lost"/"cashed_out". Same aliasing shared/results.py canonicalizes.
  @aliases %{"loss" => "lost", "cashout" => "cashed_out", "canceled" => "cancelled"}

  @void ~w(refunded cancelled void)
  @won_or_lost ~w(won lost partial_win cashed_out)
  @settled @won_or_lost ++ @void

  @doc "Lowercased, with aliases folded. nil becomes \"\"."
  def canonical(result) do
    r = (result || "") |> to_string() |> String.trim() |> String.downcase()
    Map.get(@aliases, r, r)
  end

  @doc """
  True for a finished entry whose stake came back (refunded/cancelled/void):
  not a bet in either direction. BoardLive.Performance excludes these from
  profit and ROI, as accountstore.pnl/0 and perfstats do.
  """
  def void?(result), do: canonical(result) in @void

  @doc "Every result string this codebase spells SETTLED, canonical + aliases."
  def settled_spellings, do: spellings(@settled)

  @doc false
  def spellings(values) do
    Enum.reduce(@aliases, values, fn {alias_, real}, acc ->
      if real in values and alias_ not in acc, do: acc ++ [alias_], else: acc
    end)
  end
end
