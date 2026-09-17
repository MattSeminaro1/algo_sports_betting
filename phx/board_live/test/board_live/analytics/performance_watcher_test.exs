defmodule BoardLive.Performance.WatcherTest do
  @moduledoc """
  The Watcher is what makes the Performance tab streaming for writers
  outside this VM -- chiefly the daily Python reconciliation. Tested against
  a scratch board.db, never the real one.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Performance

  setup do
    tmp =
      Path.join(
        System.tmp_dir!(),
        "board_live_watcher_test_#{System.unique_integer([:positive])}"
      )

    File.mkdir_p!(Path.join(tmp, "data"))
    db = Path.join([tmp, "data", "board.db"])
    {:ok, conn} = Exqlite.Sqlite3.open(db)

    :ok =
      Exqlite.Sqlite3.execute(conn, """
      CREATE TABLE transactions(txn_id TEXT PRIMARY KEY, kind TEXT, amount_cents INTEGER,
        status TEXT, created_at TEXT, ingest_ts REAL NOT NULL);
      CREATE TABLE account_snapshots(ts REAL PRIMARY KEY, credit_cents INTEGER);
      CREATE TABLE entries(entry_id TEXT PRIMARY KEY, ingest_ts REAL);
      CREATE TABLE runs(run_id INTEGER PRIMARY KEY AUTOINCREMENT, job TEXT, started_ts REAL,
        ended_ts REAL, status TEXT, error TEXT, metrics TEXT);
      INSERT INTO transactions VALUES ('t1', 'withdrawal', 5000, 'pending', '2026-09-10T00:00:00Z', 1.0);
      """)

    original = Application.get_env(:board_live, :repo_root)
    Application.put_env(:board_live, :repo_root, tmp)

    on_exit(fn ->
      Application.put_env(:board_live, :repo_root, original)
      :erlang.garbage_collect()
      File.rm_rf(tmp)
    end)

    %{conn: conn}
  end

  test "an in-place correction changes the fingerprint even though the count doesn't", %{
    conn: conn
  } do
    before = Performance.fingerprint()

    # The fix the daily check exists for: a pending withdrawal that has since
    # completed. Same row count; only ingest_ts moves.
    :ok =
      Exqlite.Sqlite3.execute(
        conn,
        "UPDATE transactions SET status = 'completed', ingest_ts = 2.0 WHERE txn_id = 't1'"
      )

    refute Performance.fingerprint() == before
  end

  test "a new account_batch run changes the fingerprint", %{conn: conn} do
    before = Performance.fingerprint()

    :ok =
      Exqlite.Sqlite3.execute(
        conn,
        "INSERT INTO runs(job, started_ts, status) VALUES ('account_batch', 1.0, 'running')"
      )

    refute Performance.fingerprint() == before
  end

  test "broadcasts :performance_updated when an outside writer changes board.db", %{conn: conn} do
    Phoenix.PubSub.subscribe(BoardLive.PubSub, Performance.topic())
    start_supervised!({Performance.Watcher, name: :watcher_test, interval_ms: 20})

    # The first read is the baseline, not a change.
    refute_receive :performance_updated, 100

    :ok =
      Exqlite.Sqlite3.execute(
        conn,
        "INSERT INTO transactions VALUES ('t2', 'deposit', 1000, 'completed', '2026-09-11T00:00:00Z', 3.0)"
      )

    assert_receive :performance_updated, 1_000
  end
end
