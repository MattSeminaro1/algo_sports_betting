defmodule BoardLive.Relay.StoreTest do
  @moduledoc """
  Tests against a scratch SQLite file shaped exactly like the real
  data/board.db's schema (board, account_snapshots, entries) -- never
  the real project database. Uses BoardLive.Sqlite (read-only) to verify
  what BoardLive.Relay.Store (write) actually wrote, the same
  write-then-read-back pattern every other store test in this app uses.
  """
  use ExUnit.Case, async: false

  alias BoardLive.{Relay.Store, Sqlite}

  @board_columns ~w(projection_id player player_key team league stat stat_key line tier
                     status start_time is_promo source updated player_id game_id
                     wager_sides flash_line)a
  @snapshot_columns ~w(ts credit_cents withdrawable_cents deposited_cents won_cents
                        promo_cents n_entries entries_won)a
  @entry_columns ~w(entry_id code result game_mode sport parlay_count amount_bet_cents
                     amount_won_cents amount_to_win_cents created_at updated_at settled
                     payout_ladder pick_protection is_perfect_lineup promo_tag
                     first_settled_at cashed_out_at leg_ids source raw ingest_ts created_ts)a
  @transaction_columns ~w(txn_id kind amount_cents status method created_at ts raw ingest_ts)a

  setup do
    tmp =
      Path.join(System.tmp_dir!(), "board_live_store_test_#{System.unique_integer([:positive])}")

    File.mkdir_p!(tmp)
    db_path = Path.join(tmp, "board.db")

    {:ok, conn} = Exqlite.Sqlite3.open(db_path)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE board(
        projection_id TEXT PRIMARY KEY, player TEXT, player_key TEXT, team TEXT,
        league TEXT, stat TEXT, stat_key TEXT, line REAL, tier TEXT, status TEXT,
        start_time TEXT, is_promo INTEGER, source TEXT, updated REAL,
        player_id TEXT, game_id TEXT, wager_sides TEXT, flash_line REAL
      )
      """)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE account_snapshots(
        ts REAL PRIMARY KEY, credit_cents INTEGER, withdrawable_cents INTEGER,
        deposited_cents INTEGER, won_cents INTEGER, promo_cents INTEGER,
        n_entries INTEGER, entries_won INTEGER
      )
      """)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE entries(
        entry_id TEXT PRIMARY KEY, code TEXT, result TEXT, game_mode TEXT, sport TEXT,
        parlay_count INTEGER, amount_bet_cents INTEGER, amount_won_cents INTEGER,
        amount_to_win_cents INTEGER, created_at TEXT, updated_at TEXT, settled INTEGER,
        payout_ladder TEXT, pick_protection INTEGER, is_perfect_lineup INTEGER,
        promo_tag INTEGER, first_settled_at TEXT, cashed_out_at TEXT, leg_ids TEXT,
        source TEXT, raw TEXT, ingest_ts REAL, created_ts REAL
      )
      """)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE transactions(
        txn_id TEXT PRIMARY KEY, kind TEXT, amount_cents INTEGER, status TEXT,
        method TEXT, created_at TEXT, ts REAL, raw TEXT, ingest_ts REAL NOT NULL
      )
      """)

    Exqlite.Sqlite3.close(conn)
    on_exit(fn -> File.rm_rf!(tmp) end)
    %{db_path: db_path}
  end

  defp board_row(overrides \\ %{}) do
    Map.merge(
      %{
        "projection_id" => "p1",
        "player_display_name" => "Aaron Judge",
        "player_team" => "NYY",
        "league" => "MLB",
        "stat_type" => "Home Runs",
        "line_score" => 0.5,
        "tier" => "standard",
        "status" => "pre_game",
        "start_time" => "2026-09-14T23:00:00Z",
        "is_promo" => false
      },
      overrides
    )
  end

  describe "upsert_board_rows/4" do
    test "writes a fresh row with the computed player_key/stat_key, player_id/game_id nil", %{
      db_path: db_path
    } do
      assert Store.upsert_board_rows(db_path, [board_row()], "live") == 1

      [row] = Sqlite.query(db_path, "SELECT * FROM board", [], @board_columns)
      assert row.projection_id == "p1"
      assert row.player == "Aaron Judge"
      assert row.player_key == "aaron judge"
      assert row.stat_key == "home runs"
      assert row.line == 0.5
      assert row.source == "live"
      assert row.is_promo == 0
      assert row.player_id == nil
      assert row.game_id == nil
    end

    test "a row missing a required field is skipped, not crashed on", %{db_path: db_path} do
      missing_line = Map.delete(board_row(), "line_score")
      assert Store.upsert_board_rows(db_path, [missing_line], "live") == 0
      assert Sqlite.query(db_path, "SELECT * FROM board", [], @board_columns) == []
    end

    test "an upsert never regresses an existing player_id/game_id back to nil", %{
      db_path: db_path
    } do
      # Simulates a row batch_pickem/scrape.py already resolved via
      # shared/identity.py (which this port doesn't attempt) -- an Elixir
      # upsert of the SAME projection_id must not silently erase that.
      {:ok, conn} = Exqlite.Sqlite3.open(db_path)

      {:ok, stmt} =
        Exqlite.Sqlite3.prepare(conn, """
        INSERT INTO board VALUES('p1','Aaron Judge','aaron judge','NYY','MLB','Home Runs',
          'home runs',0.5,'standard','pre_game','2026-09-14T23:00:00Z',0,'scrape',
          1700000000.0,'mlb:aaron_judge','mlb:2026-09-14:yankees@astros',NULL,NULL)
        """)

      :done = Exqlite.Sqlite3.step(conn, stmt)
      Exqlite.Sqlite3.close(conn)

      assert Store.upsert_board_rows(db_path, [board_row()], "live") == 1

      [row] = Sqlite.query(db_path, "SELECT * FROM board", [], @board_columns)
      assert row.source == "live"
      assert row.player_id == "mlb:aaron_judge"
      assert row.game_id == "mlb:2026-09-14:yankees@astros"
    end

    test "an empty row list writes nothing and doesn't error", %{db_path: db_path} do
      assert Store.upsert_board_rows(db_path, [], "live") == 0
    end
  end

  describe "record_account/3" do
    test "converts dollar amounts to integer cents", %{db_path: db_path} do
      attrs = %{
        "credit" => 123.45,
        "withdrawable_credit" => 100.0,
        "deposited_amount" => 500.0,
        "amount_won" => 50.5,
        "promo" => 0.0,
        "number_of_entries" => 10,
        "entries_won" => 4
      }

      assert Store.record_account(db_path, attrs, 1_700_000_000.0) == 1

      [row] = Sqlite.query(db_path, "SELECT * FROM account_snapshots", [], @snapshot_columns)
      assert row.credit_cents == 12345
      assert row.withdrawable_cents == 10000
      assert row.deposited_cents == 50000
      assert row.won_cents == 5050
      assert row.n_entries == 10
      assert row.entries_won == 4
    end

    test "writing the same ts twice is a no-op, not a duplicate or an error", %{db_path: db_path} do
      attrs = %{"credit" => 100.0}
      Store.record_account(db_path, attrs, 1_700_000_000.0)
      Store.record_account(db_path, %{"credit" => 999.0}, 1_700_000_000.0)

      rows = Sqlite.query(db_path, "SELECT * FROM account_snapshots", [], @snapshot_columns)
      assert length(rows) == 1
      # ON CONFLICT DO NOTHING -- the second (different) value never wins.
      assert hd(rows).credit_cents == 10000
    end

    test "missing attrs become nil, not a crash", %{db_path: db_path} do
      assert Store.record_account(db_path, %{}, 1_700_000_000.0) == 1
      [row] = Sqlite.query(db_path, "SELECT * FROM account_snapshots", [], @snapshot_columns)
      assert row.credit_cents == nil
    end
  end

  describe "record_entries/4" do
    defp entry(overrides \\ %{}) do
      %{
        "id" => "e1",
        "attributes" =>
          Map.merge(
            %{
              "uuid" => "e1",
              "result" => "won",
              "game_mode" => "flex",
              "sport" => "MLB",
              "parlay_count" => 3,
              "amount_bet_cents" => 2000,
              "amount_won_cents" => 6000,
              "created_at" => "2026-09-14T20:00:00.000-04:00"
            },
            overrides
          )
      }
    end

    test "writes the core columns BoardLive.Performance reads, settled derived from result", %{
      db_path: db_path
    } do
      assert Store.record_entries(db_path, [entry()], 1_700_000_000.0) == 1

      [row] = Sqlite.query(db_path, "SELECT * FROM entries", [], @entry_columns)
      assert row.entry_id == "e1"
      assert row.result == "won"
      assert row.sport == "MLB"
      assert row.amount_bet_cents == 2000
      assert row.amount_won_cents == 6000
      assert row.settled == 1
      assert row.source == "entries"
      assert row.payout_ladder == nil
      assert row.pick_protection == nil
    end

    test "an unsettled result is not marked settled" do
      # A pure-logic check via Results, matching what record_entries relies
      # on -- "open" is a real /v1/entries result and must never read as
      # settled just because SOME string was present.
      refute "open" in BoardLive.Relay.Results.settled_spellings()
    end

    test "an update never regresses payout_ladder/pick_protection already written by Python", %{
      db_path: db_path
    } do
      {:ok, conn} = Exqlite.Sqlite3.open(db_path)

      {:ok, stmt} =
        Exqlite.Sqlite3.prepare(conn, """
        INSERT INTO entries VALUES('e1',NULL,'unsettled','flex','MLB',3,2000,0,6000,
          '2026-09-14T20:00:00.000-04:00',NULL,0,'[[6.0]]',0,NULL,0,NULL,NULL,NULL,
          'entries',NULL,1699999999.0,1757880000.0)
        """)

      :done = Exqlite.Sqlite3.step(conn, stmt)
      Exqlite.Sqlite3.close(conn)

      assert Store.record_entries(db_path, [entry()], 1_700_000_000.0) == 1

      [row] = Sqlite.query(db_path, "SELECT * FROM entries", [], @entry_columns)
      # These DID update (Python's own SET list also updates them):
      assert row.result == "won"
      assert row.settled == 1
      # These must survive, COALESCE-preserved:
      assert row.payout_ladder == "[[6.0]]"
      assert row.pick_protection == 0
    end

    test "an entry missing both uuid and id is skipped, not crashed on", %{db_path: db_path} do
      bad = %{"attributes" => %{"result" => "won"}}
      assert Store.record_entries(db_path, [bad], 1_700_000_000.0) == 0
    end
  end

  describe "record_transactions/3" do
    defp txn(overrides \\ %{}) do
      %{
        "id" => "t1",
        "attributes" =>
          Map.merge(
            %{
              "transaction_type" => "deposit",
              "amount_cents" => 5000,
              "status" => "completed",
              "method" => "card",
              "created_at" => "2026-09-14T20:00:00.000-04:00"
            },
            overrides
          )
      }
    end

    test "writes a deposit row, kind derived from transaction_type", %{db_path: db_path} do
      assert Store.record_transactions(db_path, [txn()], 1_700_000_000.0) == 1

      [row] = Sqlite.query(db_path, "SELECT * FROM transactions", [], @transaction_columns)
      assert row.txn_id == "t1"
      assert row.kind == "deposit"
      assert row.amount_cents == 5000
      assert row.status == "completed"
      assert row.method == "card"
      assert row.raw != nil
    end

    test "cashout classifies as a return, not a withdrawal" do
      row = txn(%{"transaction_type" => "cashout"})

      assert BoardLive.Relay.Transactions.classify(row["attributes"]["transaction_type"]) ==
               "return"
    end

    test "amount derived from dollars when amount_cents is absent", %{db_path: db_path} do
      row = txn(%{"amount_cents" => nil, "amount" => 75.5})
      assert Store.record_transactions(db_path, [row], 1_700_000_000.0) == 1
      [saved] = Sqlite.query(db_path, "SELECT * FROM transactions", [], @transaction_columns)
      assert saved.amount_cents == 7550
    end

    test "an upsert overwrites kind/amount/status on conflict -- NOT COALESCE-preserved", %{
      db_path: db_path
    } do
      # Deliberately the opposite of board/entries: accountstore.py's own
      # upsert unconditionally overwrites these columns, so a later write
      # correcting a misclassified row must actually win, not be blocked
      # by a COALESCE guard meant for a different table's semantics.
      assert Store.record_transactions(db_path, [txn()], 1_700_000_000.0) == 1
      corrected = txn(%{"transaction_type" => "withdrawal", "amount_cents" => 9999})
      assert Store.record_transactions(db_path, [corrected], 1_700_000_001.0) == 1

      [row] = Sqlite.query(db_path, "SELECT * FROM transactions", [], @transaction_columns)
      assert row.kind == "withdrawal"
      assert row.amount_cents == 9999
    end

    test "method is left untouched on conflict, matching Python's own upsert exactly", %{
      db_path: db_path
    } do
      assert Store.record_transactions(db_path, [txn(%{"method" => "card"})], 1_700_000_000.0) ==
               1

      # No "method" key at all this time -- Python's UPDATE SET never
      # mentions method, so a second write must not blank it out either.
      again = txn() |> Map.update!("attributes", &Map.delete(&1, "method"))
      assert Store.record_transactions(db_path, [again], 1_700_000_001.0) == 1

      [row] = Sqlite.query(db_path, "SELECT * FROM transactions", [], @transaction_columns)
      assert row.method == "card"
    end

    test "a row missing every id field is skipped, not crashed on", %{db_path: db_path} do
      bad = %{"attributes" => %{"amount_cents" => 100}}
      assert Store.record_transactions(db_path, [bad], 1_700_000_000.0) == 0
    end

    test "an empty list writes nothing and doesn't error", %{db_path: db_path} do
      assert Store.record_transactions(db_path, [], 1_700_000_000.0) == 0
    end

    test "broadcasts on Store.topic/0 the moment a real row is written -- the real-time proof",
         %{db_path: db_path} do
      Phoenix.PubSub.subscribe(BoardLive.PubSub, Store.topic())
      assert Store.record_transactions(db_path, [txn()], 1_700_000_000.0) == 1
      assert_receive :transactions_updated, 500
    end

    test "no broadcast when nothing was actually written", %{db_path: db_path} do
      Phoenix.PubSub.subscribe(BoardLive.PubSub, Store.topic())
      bad = %{"attributes" => %{"amount_cents" => 100}}
      assert Store.record_transactions(db_path, [bad], 1_700_000_000.0) == 0
      refute_receive :transactions_updated, 200
    end
  end
end
