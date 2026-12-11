defmodule BoardLive.PerformanceTest do
  @moduledoc """
  Deposits and withdrawals, against a scratch SQLite database built with the
  same transactions schema shared/accountstore.py creates -- never the real
  project's data/board.db.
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
      CREATE TABLE transactions(
        txn_id TEXT PRIMARY KEY, kind TEXT, amount_cents INTEGER, status TEXT,
        method TEXT, created_at TEXT, ts REAL, raw TEXT, ingest_ts REAL NOT NULL
      )
      """)

    insert_txn(conn, "d1", "deposit", 10_000, "2026-08-05T12:00:00-04:00")
    insert_txn(conn, "w1", "withdrawal", 4_000, "2026-08-20T12:00:00-04:00")
    # 22:30 Central on Aug 31 is 03:30 UTC on Sep 1. It happened in AUGUST
    # where the user lives, and that is where the table must put it.
    insert_txn(conn, "d2", "deposit", 2_500, "2026-08-31T22:30:00-05:00")
    insert_txn(conn, "w2", "withdrawal", 9_000, "2026-09-02T12:00:00-04:00")
    # Stakes, payouts and promos are not deposits or withdrawals.
    insert_txn(conn, "s1", "stake", 1_500, "2026-09-03T12:00:00-04:00")
    insert_txn(conn, "o1", "other", 5_000, "2026-09-03T13:00:00-04:00")

    Exqlite.Sqlite3.close(conn)

    original = Application.get_env(:board_live, :repo_root)
    Application.put_env(:board_live, :repo_root, tmp)

    on_exit(fn ->
      Application.put_env(:board_live, :repo_root, original)
      :erlang.garbage_collect()
      File.rm_rf(tmp)
    end)

    :ok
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

  test "money_rows/0 is deposits and withdrawals only, oldest first" do
    rows = Performance.money_rows()
    assert Enum.map(rows, & &1.txn_id) == ["d1", "w1", "d2", "w2"]
  end

  test "money_summary/1 totals, net is withdrawn minus deposited" do
    s = Performance.money_summary(Performance.money_rows())
    assert s.deposited_cents == 12_500
    assert s.withdrawn_cents == 13_000
    assert s.net_cents == 500
    assert {s.n_deposits, s.n_withdrawals} == {2, 2}
    assert s.first_at == "2026-08-05T12:00:00-04:00"
  end

  test "money_by_month/1 groups by Chicago month, newest first" do
    [sept, aug] = Performance.money_by_month(Performance.money_rows())

    assert {sept.month, sept.label} == {"2026-09", "September 2026"}
    assert sept.deposited_cents == 0
    assert sept.withdrawn_cents == 9_000
    assert sept.net_cents == 9_000

    # The late-night Aug 31 deposit counts in August, not September.
    assert aug.month == "2026-08"
    assert aug.deposited_cents == 12_500
    assert aug.n_deposits == 2
    assert aug.net_cents == -8_500
  end

  test "money_curve/1 runs withdrawn minus deposited after each transaction" do
    curve = Performance.money_curve(Performance.money_rows())
    assert Enum.map(curve, & &1.cum_cents) == [-10_000, -6_000, -8_500, 500]
    assert Enum.map(curve, & &1.net_cents) == [-10_000, 4_000, -2_500, 9_000]
    assert Enum.map(curve, & &1.i) == [1, 2, 3, 4]
  end

  test "nothing at all is empty and zero, not an error" do
    assert Performance.money_summary([]).net_cents == 0
    assert Performance.money_by_month([]) == []
    assert Performance.money_curve([]) == []
  end

  test "no database at all returns an empty list, not an error" do
    Application.put_env(:board_live, :repo_root, "C:/does/not/exist")
    assert Performance.money_rows() == []
  end

  test "a query that fails after the connection opens still closes it" do
    # On Windows a still-open SQLite handle blocks deleting its own file, so
    # deleting it right after a failing query is proof the close ran.
    root = Application.get_env(:board_live, :repo_root)
    db_path = Path.join([root, "data", "board.db"])

    {:ok, conn} = Exqlite.Sqlite3.open(db_path)
    :ok = Exqlite.Sqlite3.execute(conn, "DROP TABLE transactions")
    Exqlite.Sqlite3.close(conn)

    assert Performance.money_rows() == []

    :erlang.garbage_collect()
    assert File.rm(db_path) == :ok
  end
end
