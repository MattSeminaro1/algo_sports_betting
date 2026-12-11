defmodule BoardLive.Performance.ReconcileTest do
  use ExUnit.Case, async: false

  alias BoardLive.Performance
  alias BoardLive.Performance.Reconcile

  test "run_now/0 hands the task name to the configured runner, never the real one" do
    test_pid = self()

    Application.put_env(:board_live, :reconcile_runner, fn task ->
      send(test_pid, {:ran, task})
      {:ok, "SUCCESS"}
    end)

    on_exit(fn -> Application.delete_env(:board_live, :reconcile_runner) end)

    assert Reconcile.run_now() == {:ok, "SUCCESS"}
    assert_received {:ran, "board_live test -- no such task"}
  end

  describe "in_progress?/2" do
    test "a fresh running row is in progress" do
      assert Reconcile.in_progress?(%{status: "running", started_ts: 1_000.0}, 1_060)
    end

    test "an orphaned running row past the task's 2h limit is not" do
      refute Reconcile.in_progress?(%{status: "running", started_ts: 1_000.0}, 1_000 + 7_201)
    end

    test "finished runs and no run at all are not" do
      refute Reconcile.in_progress?(%{status: "ok", started_ts: 1_000.0}, 1_010)
      refute Reconcile.in_progress?(nil, 1_010)
    end
  end

  describe "Performance.last_reconcile/0" do
    setup do
      tmp =
        Path.join(
          System.tmp_dir!(),
          "board_live_reconcile_test_#{System.unique_integer([:positive])}"
        )

      File.mkdir_p!(Path.join(tmp, "data"))
      {:ok, conn} = Exqlite.Sqlite3.open(Path.join([tmp, "data", "board.db"]))

      :ok =
        Exqlite.Sqlite3.execute(conn, """
        CREATE TABLE runs(run_id INTEGER PRIMARY KEY AUTOINCREMENT, job TEXT, started_ts REAL,
          ended_ts REAL, status TEXT, error TEXT, metrics TEXT);
        INSERT INTO runs(job, started_ts, status, metrics) VALUES ('account_batch', 1.0, 'ok', '{}');
        INSERT INTO runs(job, started_ts, status, metrics) VALUES ('digest', 2.0, 'ok', '{}');
        INSERT INTO runs(job, started_ts, status, metrics) VALUES ('account_batch', 3.0, 'ok',
          '{"reconcile": {"ok": true, "missing": 2, "changed": 1}}');
        """)

      Exqlite.Sqlite3.close(conn)
      original = Application.get_env(:board_live, :repo_root)
      Application.put_env(:board_live, :repo_root, tmp)

      on_exit(fn ->
        Application.put_env(:board_live, :repo_root, original)
        :erlang.garbage_collect()
        File.rm_rf(tmp)
      end)
    end

    test "is the newest account_batch run, metrics decoded" do
      run = Performance.last_reconcile()
      assert run.started_ts == 3.0
      assert run.metrics["reconcile"]["missing"] == 2
    end

    test "no database is nil, not an error" do
      Application.put_env(:board_live, :repo_root, "C:/does/not/exist")
      assert Performance.last_reconcile() == nil
    end
  end
end
