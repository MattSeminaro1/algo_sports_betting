defmodule BoardLive.SqliteTest do
  @moduledoc """
  Direct tests of the shared query helper, against a scratch SQLite file
  -- never the real project's data/board.db. BoardLive.PerformanceTest
  already covers this indirectly through recent_snapshots/1 and
  recent_entries/1; this covers query/4 itself, including the
  connection-leak fix, independent of any one caller's schema.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Sqlite

  setup do
    tmp =
      Path.join(System.tmp_dir!(), "board_live_sqlite_test_#{System.unique_integer([:positive])}")

    File.mkdir_p!(tmp)
    db_path = Path.join(tmp, "scratch.db")

    {:ok, conn} = Exqlite.Sqlite3.open(db_path)
    :ok = Exqlite.Sqlite3.execute(conn, "CREATE TABLE widgets(id INTEGER PRIMARY KEY, name TEXT)")
    {:ok, stmt} = Exqlite.Sqlite3.prepare(conn, "INSERT INTO widgets(id, name) VALUES (?1, ?2)")
    :ok = Exqlite.Sqlite3.bind(stmt, [1, "alpha"])
    :done = Exqlite.Sqlite3.step(conn, stmt)
    {:ok, stmt2} = Exqlite.Sqlite3.prepare(conn, "INSERT INTO widgets(id, name) VALUES (?1, ?2)")
    :ok = Exqlite.Sqlite3.bind(stmt2, [2, "beta"])
    :done = Exqlite.Sqlite3.step(conn, stmt2)
    Exqlite.Sqlite3.close(conn)

    on_exit(fn -> File.rm_rf!(tmp) end)
    %{db_path: db_path}
  end

  test "maps rows onto the given columns, in query order", %{db_path: db_path} do
    rows = Sqlite.query(db_path, "SELECT id, name FROM widgets ORDER BY id", [], ~w(id name)a)
    assert rows == [%{id: 1, name: "alpha"}, %{id: 2, name: "beta"}]
  end

  test "binds args positionally", %{db_path: db_path} do
    rows = Sqlite.query(db_path, "SELECT name FROM widgets WHERE id = ?1", [2], ~w(name)a)
    assert rows == [%{name: "beta"}]
  end

  test "a nonexistent file returns [], not an error" do
    assert Sqlite.query("C:/does/not/exist.db", "SELECT 1", [], ~w(x)a) == []
  end

  test "a query against a missing table returns [], not an error", %{db_path: db_path} do
    assert Sqlite.query(db_path, "SELECT * FROM nope", [], ~w(x)a) == []
  end

  test "a failed query still closes its connection (doesn't leak the handle)", %{db_path: db_path} do
    # Same proof BoardLive.PerformanceTest uses: a still-open SQLite
    # handle blocks deleting its own file on Windows, so a successful
    # delete right after a failing query is deterministic, not inferred
    # -- PROVIDED nothing else still references the underlying NIF
    # resource. setup/0's own connection (used to create the schema and
    # insert fixture rows) is already out of scope by the time the test
    # body runs, but its resource is only reclaimed on GC, not the moment
    # it goes out of scope -- an explicit collect makes this deterministic
    # rather than a real bug being masked by however fast GC happens to
    # run on a given pass.
    :erlang.garbage_collect()
    assert Sqlite.query(db_path, "SELECT * FROM nope", [], ~w(x)a) == []
    assert File.rm(db_path) == :ok
  end
end
