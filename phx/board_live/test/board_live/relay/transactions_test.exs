defmodule BoardLive.Relay.TransactionsTest do
  @moduledoc """
  Fixtures shaped like the real captured payloads pickem_bridge.py's own
  TXN_HINTS/_looks_like_ledger logic was written against (see the
  (retired) file's own comments, recovered from git history) -- not
  invented shapes.
  """
  use ExUnit.Case, async: true
  alias BoardLive.Relay.Transactions

  describe "classify/1" do
    test "deposit and withdrawal map to their own direction" do
      assert Transactions.classify("deposit") == "deposit"
      assert Transactions.classify("withdrawal") == "withdrawal"
    end

    test "cashout is a RETURN, not a withdrawal -- it pays INTO the balance" do
      assert Transactions.classify("cashout") == "return"
    end

    test "entry_placed and entry_unsettled are stakes" do
      assert Transactions.classify("entry_placed") == "stake"
      assert Transactions.classify("entry_unsettled") == "stake"
    end

    test "entry_won and entry_refunded are returns" do
      assert Transactions.classify("entry_won") == "return"
      assert Transactions.classify("entry_refunded") == "return"
    end

    test "an unrecognized kind is other, not guessed at" do
      assert Transactions.classify("some_new_kind") == "other"
    end

    test "case and hyphen-insensitive" do
      assert Transactions.classify("DEPOSIT") == "deposit"
      assert Transactions.classify("entry-placed") == "stake"
    end

    test "nil is other, not a crash" do
      assert Transactions.classify(nil) == "other"
    end
  end

  describe "looks_like_ledger?/1" do
    test "an amount key plus a direction word is a ledger row" do
      rows = [%{"attributes" => %{"amount_cents" => 5000, "transaction_type" => "deposit"}}]
      assert Transactions.looks_like_ledger?(rows)
    end

    test "an amount alone, with no direction word, is not enough" do
      rows = [%{"attributes" => %{"amount_cents" => 5000, "type" => "member_transaction"}}]
      refute Transactions.looks_like_ledger?(rows)
    end

    test "a direction-sounding word alone, with no amount key, is not enough" do
      rows = [%{"attributes" => %{"status" => "completed", "transaction_type" => "deposit"}}]
      refute Transactions.looks_like_ledger?(rows)
    end

    test "an entries list (amounts, no direction word) is correctly rejected" do
      # A new_wager row: has amount_bet_cents-style fields but never a
      # deposit/withdraw/cashout word anywhere on it.
      rows = [
        %{"attributes" => %{"amount" => 20.0, "result" => "pending"}, "type" => "new_wager"}
      ]

      refute Transactions.looks_like_ledger?(rows)
    end

    test "empty list, nil, or garbage input never raises" do
      refute Transactions.looks_like_ledger?([])
      refute Transactions.looks_like_ledger?(nil)
      refute Transactions.looks_like_ledger?("not a list")
    end
  end

  describe "url_hints_transactions?/1" do
    test "matches any of the known hint words, case-insensitively" do
      assert Transactions.url_hints_transactions?(
               "https://api.prizepicks.com/member_transactions"
             )

      assert Transactions.url_hints_transactions?("https://api.prizepicks.com/WALLET/history")
    end

    test "an unrelated URL doesn't match" do
      refute Transactions.url_hints_transactions?("https://api.prizepicks.com/v1/entries")
    end
  end

  describe "unwrap/1" do
    test "unwraps the /member_transactions shape -- a list of {data: {...}} items" do
      list = [
        %{"data" => %{"id" => "t1", "attributes" => %{"amount_cents" => 100}}},
        %{"data" => %{"id" => "t2", "attributes" => %{"amount_cents" => 200}}}
      ]

      assert [%{"id" => "t1"}, %{"id" => "t2"}] = Transactions.unwrap(list)
    end

    test "a bare resource (no data wrapper) is kept as-is" do
      list = [%{"id" => "t1", "attributes" => %{"amount_cents" => 100}}]
      assert [%{"id" => "t1"}] = Transactions.unwrap(list)
    end

    test "an item with neither attributes nor id is dropped, not crashed on" do
      list = [%{"data" => %{"amount_cents" => 100}}]
      assert Transactions.unwrap(list) == []
    end

    test "non-list input returns an empty list rather than raising" do
      assert Transactions.unwrap(%{"data" => []}) == []
      assert Transactions.unwrap(nil) == []
    end
  end
end
