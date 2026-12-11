defmodule BoardLive.Sqlite do
  @moduledoc """
  Shared read-only query helper for data/board.db -- the one database more
  than one part of this app reads (BoardLive.Performance for account
  data, BoardLive.Board for the live board). Centralized here rather than
  duplicated in each so the connection-lifecycle bug found in
  BoardLive.Performance (a query that failed after `open` succeeded never
  closed its connection -- a real leak on every failed query, not a rare
  edge case) only ever needs fixing in one place.

  Read-only and defensive throughout: WAL mode (shared/db.py opens
  board.db in WAL) is what makes reading this safely from a second
  process, concurrently with Python's own writer, a supported thing to do
  at all, but every caller here still treats "no rows" and "database
  briefly locked" as the same non-fatal outcome ([]), never a crash --
  this is a live database a Python process is actively writing to.
  """
  require Logger

  @doc """
  Every row from `sql` (with `args` bound positionally) against the
  SQLite file at `path`, mapped onto `columns` in the order the SELECT
  lists them. Returns `[]` for a missing file, a locked/busy database, a
  schema mismatch, or any other failure -- never raises, and never leaks
  the connection regardless of where the query fails.
  """
  def query(path, sql, args, columns) do
    with true <- File.exists?(path),
         {:ok, conn} <- Exqlite.Sqlite3.open(path, mode: :readonly) do
      try do
        with {:ok, stmt} <- Exqlite.Sqlite3.prepare(conn, sql),
             :ok <- Exqlite.Sqlite3.bind(stmt, args),
             {:ok, rows} <- Exqlite.Sqlite3.fetch_all(conn, stmt) do
          Enum.map(rows, &row_to_map(&1, columns))
        else
          _ -> []
        end
      after
        Exqlite.Sqlite3.close(conn)
      end
    else
      _ -> []
    end
  rescue
    e ->
      Logger.warning("BoardLive.Sqlite: query against #{path} failed (#{Exception.message(e)})")
      []
  end

  defp row_to_map(row, columns), do: columns |> Enum.zip(row) |> Map.new()
end
