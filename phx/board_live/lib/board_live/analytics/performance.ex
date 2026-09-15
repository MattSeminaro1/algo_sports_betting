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

  The actual query mechanics (open/prepare/bind/fetch, and the connection-
  lifecycle care that takes) live in BoardLive.Sqlite, shared with
  BoardLive.Board -- this module is just the two queries and their column
  shapes.
  """
  alias BoardLive.Sqlite

  @snapshot_columns ~w(ts credit_cents withdrawable_cents deposited_cents won_cents promo_cents n_entries entries_won)a
  @entry_columns ~w(entry_id result game_mode sport parlay_count amount_bet_cents amount_won_cents created_at settled)a

  @doc "Most recent `limit` account balance snapshots, newest first."
  def recent_snapshots(limit \\ 30) do
    Sqlite.query(
      db_path(),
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
    Sqlite.query(
      db_path(),
      """
      SELECT entry_id, result, game_mode, sport, parlay_count, amount_bet_cents,
             amount_won_cents, created_at, settled
      FROM entries ORDER BY created_at DESC LIMIT ?1
      """,
      [limit],
      @entry_columns
    )
  end

  defp db_path do
    root = Application.get_env(:board_live, :repo_root, ".")
    Path.join(root, "data/board.db")
  end
end
