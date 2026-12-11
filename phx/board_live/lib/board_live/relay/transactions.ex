defmodule BoardLive.Relay.Transactions do
  @moduledoc """
  Pure detection/classification logic for the browser extension's account
  transaction traffic -- deposits, withdrawals, and the stake/return rows
  that move money inside the account rather than across its boundary.

  Ported from prediction/pickem_bridge.py (retired 2026-09-15, see
  BoardLive.Relay.Handler) and shared/accountstore.py, which stays Python
  and unported for its real settlement math (see BoardLive.Relay.Store's
  moduledoc) -- but classify/1 and the ledger-detection heuristic below
  are pure vocabulary, the same shape as BoardLive.Relay.Results, so they
  belong here rather than staying duplicated only in a deleted file.

  WHY DETECTION IS A HEURISTIC, NOT A URL MATCH: /member_transactions was
  never observed until pp_account.py's own discover_transactions() went
  looking for it by watching what the transaction-log PAGE fetches --
  eight guessed endpoint names all missed first. So the reliable test is
  the BODY, not the route: a JSON:API row that carries an amount AND a
  direction word (deposit/withdraw/cashout/...) is a ledger entry
  whatever the URL happens to be called. TXN_HINTS below is kept only as
  a cheap first check.
  """

  @txn_hints ~w(member_transactions transact wallet payment ledger cashier activity)
  @txn_kind_words ~w(deposit withdraw cashout cash_out payout purchase refund credit)
  @txn_amount_keys ~w(amount_cents amount amount_in_cents value_cents)

  @money_in ~w(deposit)
  @money_out ~w(withdrawal)
  @stake ~w(entry_placed entry_unsettled)
  @return_kinds ~w(entry_won entry_refunded cashout)

  @doc "Cheap first check: does the URL itself hint at a transaction/ledger endpoint?"
  def url_hints_transactions?(url) when is_binary(url) do
    low = String.downcase(url)
    Enum.any?(@txn_hints, &String.contains?(low, &1))
  end

  def url_hints_transactions?(_), do: false

  @doc """
  True when a JSON:API `data` list looks like money moving in and out,
  whatever the route is called. Deliberately strict: it must find BOTH an
  amount key AND a direction word, so it can never match an entries list
  (which also carries amounts -- a `new_wager` row carries no direction
  word at all).
  """
  def looks_like_ledger?([first | _]) when is_map(first) do
    attrs = if is_map(first["attributes"]), do: first["attributes"], else: first

    if is_map(attrs) and Enum.any?(@txn_amount_keys, &Map.has_key?(attrs, &1)) do
      blob =
        [
          attrs["type"],
          attrs["kind"],
          attrs["transaction_type"],
          attrs["category"],
          attrs["name"],
          first["type"]
        ]
        |> Enum.map_join(" ", &to_string(&1 || ""))
        |> String.downcase()

      Enum.any?(@txn_kind_words, &String.contains?(blob, &1))
    else
      false
    end
  end

  def looks_like_ledger?(_), do: false

  @doc """
  Pulls transaction objects out of a raw /member_transactions-shaped
  response: a LIST at the top level, each item wrapping its own row
  under a "data" key (NOT the {"data": [...]} shape the rest of the API
  uses -- that difference alone silently dropped every transaction the
  first time this was written, since `doc["data"]` isn't how a list
  indexes).
  """
  def unwrap(list) when is_list(list) do
    list
    |> Enum.map(fn
      %{"data" => inner} when is_map(inner) -> inner
      %{} = row -> row
      _ -> nil
    end)
    |> Enum.filter(&keeps?/1)
  end

  def unwrap(_), do: []

  defp keeps?(nil), do: false
  defp keeps?(row), do: not is_nil(row["attributes"]) or not is_nil(row["id"])

  @doc """
  One of deposit | withdrawal | stake | return | other. Exact matching on
  the vendor's own transaction_type, not substring sniffing -- "cashout"
  contains "cash" and "out" and means the OPPOSITE of what that suggests
  (cashing a bet out early pays INTO the balance).
  """
  def classify(kind) do
    k =
      kind
      |> normalize()
      |> String.trim()
      |> String.downcase()
      |> String.replace("-", "_")

    cond do
      k in @money_in -> "deposit"
      k in @money_out -> "withdrawal"
      k in @stake -> "stake"
      k in @return_kinds -> "return"
      true -> "other"
    end
  end

  defp normalize(nil), do: ""
  defp normalize(k), do: to_string(k)
end
