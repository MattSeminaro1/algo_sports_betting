defmodule BoardLive.Ops.JobsTest do
  # async: false -- points the global :jobs_db_path / :agent_daemon_log_path
  # app env at a scratch directory.
  use ExUnit.Case, async: false

  alias BoardLive.Ops.Jobs
  import BoardLive.JobsFixtures

  setup do
    tmp = Path.join(System.tmp_dir!(), "board_live_jobs_#{System.unique_integer([:positive])}")
    File.mkdir_p!(tmp)
    db = Path.join(tmp, "board.db")
    log = Path.join(tmp, "agent_daemon.log")
    prev_db = Application.get_env(:board_live, :jobs_db_path)
    prev_log = Application.get_env(:board_live, :agent_daemon_log_path)
    Application.put_env(:board_live, :jobs_db_path, db)
    Application.put_env(:board_live, :agent_daemon_log_path, log)

    on_exit(fn ->
      Application.put_env(:board_live, :jobs_db_path, prev_db)
      Application.put_env(:board_live, :agent_daemon_log_path, prev_log)
      File.rm_rf(tmp)
    end)

    %{db: db, log: log}
  end

  test "an instruction round-trips as a queued row the daemon can claim", %{db: db} do
    create_jobs_db(db)
    assert {:ok, id} = Jobs.enqueue("  add NHL shots  ", source: "board_live:me")

    assert [job] = Jobs.recent()
    assert job.id == id
    assert job.kind == "instruct"
    assert job.text == "add NHL shots"
    assert job.status == "queued"
    assert job.source == "board_live:me"
    assert is_float(job.created_ts)
  end

  test "a restart is its own kind, as shared/jobs.py's UI path wrote it", %{db: db} do
    create_jobs_db(db)
    assert {:ok, _} = Jobs.enqueue_restart()
    assert [%{kind: "restart", text: "restart the daemon"}] = Jobs.recent()
  end

  test "empty and over-long text are refused, mirroring shared/jobs.py", %{db: db} do
    create_jobs_db(db)
    assert {:error, "empty instruction"} = Jobs.enqueue("   ")
    assert {:error, "instruction too long" <> _} = Jobs.enqueue(String.duplicate("x", 4001))
    assert Jobs.recent() == []
  end

  test "a missing database fails closed and is never created", %{db: db} do
    assert {:error, "no database at" <> _} = Jobs.enqueue("anything")
    refute File.exists?(db)
    assert Jobs.recent() == []
  end

  test "recent is newest first and decodes the daemon's result JSON", %{db: db} do
    create_jobs_db(db)
    {:ok, _} = Jobs.enqueue("first")
    {:ok, second} = Jobs.enqueue("second")

    exec(
      db,
      ~s(UPDATE jobs SET status='done', result='{"sha":"abc1234def","pushed":true}' WHERE id=#{second})
    )

    assert [
             %{text: "second", result: %{"sha" => "abc1234def", "pushed" => true}},
             %{text: "first"}
           ] =
             Jobs.recent()
  end

  test "daemon liveness and log tail come from agent_daemon.log", %{log: log} do
    assert Jobs.daemon_seen_s() == nil
    assert Jobs.log_tail() == []

    File.write!(log, Enum.map_join(1..50, "", &"2026-09-16 21:00:00  line #{&1}\r\n"))
    assert Jobs.daemon_seen_s() in 0..5
    tail = Jobs.log_tail(3)

    assert tail == [
             "2026-09-16 21:00:00  line 48",
             "2026-09-16 21:00:00  line 49",
             "2026-09-16 21:00:00  line 50"
           ]
  end
end
