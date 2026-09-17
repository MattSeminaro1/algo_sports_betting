defmodule BoardLive.Ops.Jobs do
  @moduledoc """
  The agent daemon's job queue, from the Elixir side: the `jobs` table in
  data/board.db that run/agent_daemon.py polls every 3 seconds.

  Replaces the Python UI's Ops page (prediction/pickem_ui.py's
  `/api/instruct` + `/api/ops`, retired 2026-09-16). The schema, validation
  and statuses are shared/jobs.py's -- this module only ever INSERTs a
  `queued` row and reads rows back. Claiming, running, committing and pushing
  stay entirely in Python.

  What a queued `instruct` row does is serious: the daemon hands the text to
  an unattended Claude run that commits to main and pushes. So this module
  does no authorization of its own on purpose -- the caller must have
  checked `BoardLiveWeb.TailscaleIdentity.authorized?/1` first -- and it never
  creates board.db (no :create mode, File.exists? first), so a bad path fails
  closed instead of queueing into a file nothing reads.
  """
  require Logger

  # shared/jobs.py MAX_TEXT. Python's len() counts code points, as does
  # String.length/1.
  @max_text 4000
  @busy_timeout_ms 10_000

  @columns ~w(id kind text status created_ts started_ts finished_ts result source)a

  def max_text, do: @max_text

  @doc "Queue a free-text instruction. `{:ok, id}` or `{:error, reason}`."
  def enqueue(text, opts \\ []) do
    kind = Keyword.get(opts, :kind, "instruct")
    source = Keyword.get(opts, :source, "board_live")
    text = String.trim(text || "")

    cond do
      text == "" ->
        {:error, "empty instruction"}

      String.length(text) > @max_text ->
        {:error, "instruction too long (#{String.length(text)} > #{@max_text})"}

      true ->
        insert(kind, text, source)
    end
  end

  @doc "Queue a daemon restart, same row shared/jobs.py's UI path wrote."
  def enqueue_restart(opts \\ []),
    do: enqueue("restart the daemon", Keyword.put(opts, :kind, "restart"))

  @doc "The newest `limit` jobs, newest first, with `result` JSON-decoded."
  def recent(limit \\ 15) do
    db_path()
    |> BoardLive.Sqlite.query(
      "SELECT id, kind, text, status, created_ts, started_ts, finished_ts, result, source " <>
        "FROM jobs ORDER BY id DESC LIMIT ?1",
      [limit],
      @columns
    )
    |> Enum.map(&decode_result/1)
  end

  @doc """
  Seconds since the daemon last wrote its log, or nil if it never has. The
  daemon logs on start and on every job, so the log's mtime is its liveness
  signal -- the same one the Python Ops page used.
  """
  def daemon_seen_s(now \\ System.os_time(:second)) do
    case File.stat(log_path(), time: :posix) do
      {:ok, %{mtime: mtime}} -> max(now - mtime, 0)
      _ -> nil
    end
  end

  @doc "The last `n` lines of the daemon log (reads only the final 16KB)."
  def log_tail(n \\ 30) do
    with {:ok, %{size: size}} <- File.stat(log_path()),
         {:ok, io} <- :file.open(log_path(), [:read, :binary]) do
      try do
        offset = max(size - 16_384, 0)

        case :file.pread(io, offset, size - offset) do
          {:ok, data} ->
            data
            |> String.split(["\r\n", "\n"], trim: true)
            |> then(fn lines -> if offset > 0, do: Enum.drop(lines, 1), else: lines end)
            |> Enum.take(-n)

          _ ->
            []
        end
      after
        :file.close(io)
      end
    else
      _ -> []
    end
  end

  def db_path do
    Application.get_env(:board_live, :jobs_db_path) ||
      Path.join(repo_root(), "data/board.db")
  end

  def log_path do
    Application.get_env(:board_live, :agent_daemon_log_path) ||
      Path.join(repo_root(), "data/logs/agent_daemon.log")
  end

  defp repo_root, do: Application.get_env(:board_live, :repo_root, ".")

  defp insert(kind, text, source) do
    path = db_path()

    # mode: [:readwrite] with no :create, File.exists? first -- same guard as
    # BoardLive.Relay.Store: never bring a schema-less board.db into existence.
    with true <- File.exists?(path),
         {:ok, conn} <- Exqlite.Sqlite3.open(path, mode: [:readwrite]) do
      try do
        Exqlite.Sqlite3.set_busy_timeout(conn, @busy_timeout_ms)

        {:ok, stmt} =
          Exqlite.Sqlite3.prepare(
            conn,
            "INSERT INTO jobs(kind, text, status, created_ts, source) VALUES(?1, ?2, 'queued', ?3, ?4)"
          )

        :ok =
          Exqlite.Sqlite3.bind(stmt, [
            kind,
            text,
            System.os_time(:microsecond) / 1_000_000,
            source
          ])

        :done = Exqlite.Sqlite3.step(conn, stmt)
        {:ok, id} = Exqlite.Sqlite3.last_insert_rowid(conn)
        {:ok, id}
      after
        Exqlite.Sqlite3.close(conn)
      end
    else
      false -> {:error, "no database at #{path}"}
      {:error, reason} -> {:error, "could not open #{path}: #{inspect(reason)}"}
    end
  rescue
    e ->
      Logger.warning(
        "BoardLive.Ops.Jobs: enqueue into #{db_path()} failed (#{Exception.message(e)})"
      )

      {:error, Exception.message(e)}
  end

  defp decode_result(%{result: raw} = job) when is_binary(raw) do
    case JSON.decode(raw) do
      {:ok, decoded} -> %{job | result: decoded}
      _ -> job
    end
  end

  defp decode_result(job), do: job
end
