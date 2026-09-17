defmodule BoardLive.JobsFixtures do
  @moduledoc "A scratch data/board.db holding only shared/jobs.py's jobs table."

  # shared/jobs.py's DDL, verbatim. If Python's schema changes, the Ops tests
  # built on this are the ones that should start failing.
  @ddl """
  CREATE TABLE IF NOT EXISTS jobs(
      id          INTEGER PRIMARY KEY AUTOINCREMENT,
      kind        TEXT NOT NULL,
      text        TEXT NOT NULL,
      status      TEXT NOT NULL,
      created_ts  REAL NOT NULL,
      started_ts  REAL,
      finished_ts REAL,
      result      TEXT,
      source      TEXT
  );
  CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status, id);
  """

  def create_jobs_db(path) do
    exec(path, @ddl)
    path
  end

  def exec(path, sql) do
    {:ok, conn} = Exqlite.Sqlite3.open(path)

    try do
      :ok = Exqlite.Sqlite3.execute(conn, sql)
    after
      Exqlite.Sqlite3.close(conn)
    end
  end
end
