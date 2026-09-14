defmodule BoardLive.Performance do
  @moduledoc """
  Read-only access to data/board.db -- the SQLite database
  shared/accountstore.py already writes (account_snapshots, entries).

  Same principle as BoardLive.Board/Replay/History: this doesn't collect
  account data itself. pp_account.py's poll goes through a headed,
  DataDome-fingerprinted Chrome profile for the exact same reason the board
  scrape does (see the Docs tab) -- that stays Python regardless of
  language, and it's already a background process (a scheduled poll, not
  part of any interactive session; `python -m prediction.pp_account`).
  What's built here is the read side: a plain module, no GenServer, no
  cache -- SQLite reads are fast enough not to need one, same reasoning as
  BoardLive.History not caching its file reads.

  Deliberately NOT a port of accountstore.py's performance/1 or pnl/1.
  Those compute real settlement math -- payout ladders per entry,
  pick_protection and promo_tag handling, push-vs-loss grading -- genuine
  business logic this doesn't attempt to reproduce. This surfaces the raw
  stored rows as the database already has them: balance snapshots over
  time, and recently placed entries.

  WAL mode (shared/db.py opens board.db in WAL) is what makes reading this
  safely from a second process, concurrently with Python's own writer, a
  supported thing to do at all -- not a workaround.
  """
  require Logger

  @snapshot_columns ~w(ts credit_cents withdrawable_cents deposited_cents won_cents promo_cents n_entries entries_won)a
  @entry_columns ~w(entry_id result game_mode sport parlay_count amount_bet_cents amount_won_cents created_at settled)a

  @doc "Most recent `limit` account balance snapshots, newest first."
  def recent_snapshots(limit \\ 30) do
    query(
      """
      SELECT ts, credit_cents, withdrawable_cents, deposited_cents, won_cents,
             promo_cents, n_entries, entries_won
      FROM account_snapshots ORDER BY ts DESC LIMIT ?1
      """,
      [limit],
      @snapshot_columns
    )
  end

  @doc "Most recently created entries, newest first."
  def recent_entries(limit \\ 30) do
    query(
      """
      SELECT entry_id, result, game_mode, sport, parlay_count, amount_bet_cents,
             amount_won_cents, created_at, settled
      FROM entries ORDER BY created_at DESC LIMIT ?1
      """,
      [limit],
      @entry_columns
    )
  end

  defp query(sql, args, columns) do
    with {:ok, path} <- db_path(),
         {:ok, conn} <- Exqlite.Sqlite3.open(path, mode: :readonly) do
      # Found on review: the previous single with-chain closed conn only
      # on the success path. A failure at prepare/bind/fetch_all (a schema
      # mismatch, a locked file, any transient error) skipped straight to
      # the outer `else` and left that connection open forever -- a real
      # handle leak on every failed query, not just an unlikely edge case,
      # since query/3 runs on every mount and 1s Control-tab poll. try/after
      # guarantees the close runs whichever way the inner with-chain ends.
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
      Logger.warning("BoardLive.Performance: query failed (#{Exception.message(e)})")
      []
  end

  defp row_to_map(row, columns), do: columns |> Enum.zip(row) |> Map.new()

  defp db_path do
    root = Application.get_env(:board_live, :repo_root, ".")
    path = Path.join(root, "data/board.db")
    if File.exists?(path), do: {:ok, path}, else: :error
  end
end
