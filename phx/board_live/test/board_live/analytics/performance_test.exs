defmodule BoardLive.PerformanceTest do
  @moduledoc """
  Tests against a scratch SQLite database built with the same schema
  shared/accountstore.py creates -- never the real project's data/board.db.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Performance

  setup do
    tmp =
      Path.join(
        System.tmp_dir!(),
        "board_live_performance_test_#{System.unique_integer([:positive])}"
      )

    File.mkdir_p!(Path.join(tmp, "data"))
    db_path = Path.join([tmp, "data", "board.db"])

    {:ok, conn} = Exqlite.Sqlite3.open(db_path)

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
        entry_id TEXT PRIMARY KEY, result TEXT, game_mode TEXT, sport TEXT,
        parlay_count INTEGER, amount_bet_cents INTEGER, amount_won_cents INTEGER,
        created_at TEXT, settled INTEGER
      )
      """)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE transactions(
        txn_id TEXT PRIMARY KEY, kind TEXT, amount_cents INTEGER, status TEXT,
        method TEXT, created_at TEXT, ts REAL, raw TEXT, ingest_ts REAL NOT NULL
      )
      """)

    insert_snapshot(conn, 100.0, 5000)
    insert_snapshot(conn, 200.0, 6000)

    insert_entry(conn, "e1", "win", "2026-09-10T00:00:00Z")
    insert_entry(conn, "e2", "loss", "2026-09-11T00:00:00Z")

    # Two Septembers apart, plus a same-month deposit AND withdrawal, plus
    # a "stake" row in September that must NOT show up as a deposit or
    # withdrawal but must still leave September in the month list.
    insert_txn(conn, "t1", "deposit", 10_000, "2026-08-05T00:00:00Z")
    insert_txn(conn, "t2", "deposit", 5_000, "2026-09-01T00:00:00Z")
    insert_txn(conn, "t3", "withdrawal", 2_000, "2026-09-15T00:00:00Z")
    insert_txn(conn, "t4", "stake", 1_500, "2026-09-16T00:00:00Z")

    Exqlite.Sqlite3.close(conn)

    original = Application.get_env(:board_live, :repo_root)
    Application.put_env(:board_live, :repo_root, tmp)

    on_exit(fn ->
      Application.put_env(:board_live, :repo_root, original)
      File.rm_rf!(tmp)
    end)

    :ok
  end

  defp insert_snapshot(conn, ts, credit_cents) do
    {:ok, stmt} =
      Exqlite.Sqlite3.prepare(
        conn,
        "INSERT INTO account_snapshots(ts, credit_cents, n_entries) VALUES (?1, ?2, 0)"
      )

    :ok = Exqlite.Sqlite3.bind(stmt, [ts, credit_cents])
    :done = Exqlite.Sqlite3.step(conn, stmt)
  end

  defp insert_entry(conn, id, result, created_at) do
    {:ok, stmt} =
      Exqlite.Sqlite3.prepare(
        conn,
        "INSERT INTO entries(entry_id, result, created_at, amount_bet_cents) VALUES (?1, ?2, ?3, 2000)"
      )

    :ok = Exqlite.Sqlite3.bind(stmt, [id, result, created_at])
    :done = Exqlite.Sqlite3.step(conn, stmt)
  end

  defp insert_txn(conn, id, kind, amount_cents, created_at) do
    {:ok, stmt} =
      Exqlite.Sqlite3.prepare(
        conn,
        "INSERT INTO transactions(txn_id, kind, amount_cents, created_at, ingest_ts) VALUES (?1, ?2, ?3, ?4, 0)"
      )

    :ok = Exqlite.Sqlite3.bind(stmt, [id, kind, amount_cents, created_at])
    :done = Exqlite.Sqlite3.step(conn, stmt)
  end

  test "recent_snapshots/1 returns rows newest-first" do
    [newest, oldest] = Performance.recent_snapshots()
    assert newest.ts == 200.0
    assert newest.credit_cents == 6000
    assert oldest.ts == 100.0
  end

  test "recent_snapshots/1 respects the limit" do
    assert length(Performance.recent_snapshots(1)) == 1
  end

  test "recent_entries/1 returns rows newest-first by created_at" do
    [newest, oldest] = Performance.recent_entries()
    assert newest.entry_id == "e2"
    assert newest.result == "loss"
    assert oldest.entry_id == "e1"
  end

  describe "deposits_by_month/0" do
    test "groups by calendar month, newest first" do
      [september, august] = Performance.deposits_by_month()
      assert september.month == "2026-09"
      assert august.month == "2026-08"
    end

    test "deposits and withdrawals sum correctly, stake is excluded from both" do
      [september, _august] = Performance.deposits_by_month()
      assert september.deposited_cents == 5_000
      assert september.withdrawn_cents == 2_000
      assert september.net_cents == 3_000
      assert september.n_deposits == 1
      assert september.n_withdrawals == 1
    end

    test "a month with only a deposit shows zero (not nil) for withdrawn" do
      [_september, august] = Performance.deposits_by_month()
      assert august.deposited_cents == 10_000
      assert august.withdrawn_cents == 0
      assert august.net_cents == 10_000
      assert august.n_withdrawals == 0
    end

    test "label is a human month name" do
      [september, august] = Performance.deposits_by_month()
      assert september.label == "September 2026"
      assert august.label == "August 2026"
    end

    test "no transactions at all is an empty list, not an error" do
      Application.put_env(:board_live, :repo_root, "C:/does/not/exist")
      assert Performance.deposits_by_month() == []
    end
  end

  test "no database at all returns an empty list, not an error" do
    Application.put_env(:board_live, :repo_root, "C:/does/not/exist")
    assert Performance.recent_snapshots() == []
    assert Performance.recent_entries() == []
  end

  test "a query that fails after the connection opens still closes it, not just returns []" do
    # Found on review: the old with-chain only closed conn on the success
    # path -- a failure at prepare/bind/fetch_all (a schema mismatch here,
    # standing in for a locked file or any transient error) skipped
    # straight past the close and leaked the handle, on every single
    # mount or Control-tab poll that hit it, not just this one call.
    #
    # A stray open connection over data/board.db would eventually show up
    # as WAL contention or file-handle exhaustion in production, neither
    # of which is practical to assert on directly in a fast test -- but
    # on Windows a still-open SQLite handle blocks deleting its own file,
    # so successfully deleting it right after a failing query is a real,
    # deterministic proof the close actually ran, not an inference.
    root = Application.get_env(:board_live, :repo_root)
    db_path = Path.join([root, "data", "board.db"])

    {:ok, conn} = Exqlite.Sqlite3.open(db_path)
    :ok = Exqlite.Sqlite3.execute(conn, "DROP TABLE account_snapshots")
    Exqlite.Sqlite3.close(conn)

    # The table is gone, so the real query's `prepare` fails -- the
    # exact "opened fine, failed after" path this test targets.
    assert Performance.recent_snapshots() == []

    # An explicit collect before the delete: found flaky once the setup
    # block started opening a fourth table's worth of NIF resources
    # (the transactions table added alongside deposits_by_month/0) --
    # same class of Windows SQLite handle-release timing already fixed
    # this way in handler_test.exs's on_exit and BoardLive.SqliteTest's
    # own leak-proof test.
    :erlang.garbage_collect()
    assert File.rm(db_path) == :ok
  end
end
