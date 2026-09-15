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

  Deliberately NOT a port of accountstore.py's performance/1 or pnl/1 in
  full. Those compute real settlement math -- payout ladders per entry,
  pick_protection and promo_tag handling, push-vs-loss grading -- genuine
  business logic this doesn't attempt to reproduce. recent_snapshots/1
  and recent_entries/1 surface the raw stored rows as the database
  already has them.

  deposits_by_month/0 (added 2026-09-15) IS a real, if narrower, port:
  performance/1's deposits_cents/withdrawals_cents/net_deposited_cents,
  computed per calendar month instead of one range at a time, grouped
  the same way accountstore.months/0 groups (strftime('%Y-%m',
  created_at)) so the two can never disagree about a month's boundary.
  Reads data/board.db's transactions table, which BoardLive.Relay.Store's
  record_transactions/3 now writes to in real time (see there) -- this
  is the one query on this page that updates the moment a real deposit
  or withdrawal is captured, not on a timer.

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

  @month_columns ~w(month deposited_cents withdrawn_cents n_deposits n_withdrawals)a

  @doc """
  Deposits, withdrawals and net for every calendar month the transactions
  table has data for, newest first. A month with real activity but zero
  deposits/withdrawals (all stake/return/other rows) still shows, at
  $0.00 both ways, rather than being silently omitted -- "nothing moved
  in or out this month" is a real, different fact from "no data exists".
  """
  def deposits_by_month do
    db_path()
    |> Sqlite.query(
      """
      SELECT strftime('%Y-%m', created_at) AS month,
             SUM(CASE WHEN kind = 'deposit' THEN amount_cents ELSE 0 END) AS deposited_cents,
             SUM(CASE WHEN kind = 'withdrawal' THEN amount_cents ELSE 0 END) AS withdrawn_cents,
             SUM(CASE WHEN kind = 'deposit' THEN 1 ELSE 0 END) AS n_deposits,
             SUM(CASE WHEN kind = 'withdrawal' THEN 1 ELSE 0 END) AS n_withdrawals
      FROM transactions
      WHERE created_at IS NOT NULL
      GROUP BY month
      ORDER BY month DESC
      """,
      [],
      @month_columns
    )
    |> Enum.filter(&(&1.month != nil))
    |> Enum.map(fn row ->
      row
      |> Map.put(:net_cents, (row.deposited_cents || 0) - (row.withdrawn_cents || 0))
      |> Map.put(:label, month_label(row.month))
    end)
  end

  # "YYYY-MM" -> "September 2026". Falls back to the raw key rather than
  # raising on anything strftime somehow didn't shape as expected -- a
  # display label is never worth crashing the Performance tab over.
  defp month_label(key) do
    with [y, m] <- String.split(key, "-"),
         {year, ""} <- Integer.parse(y),
         {month, ""} <- Integer.parse(m),
         {:ok, date} <- Date.new(year, month, 1) do
      Calendar.strftime(date, "%B %Y")
    else
      _ -> key
    end
  end

  defp db_path do
    root = Application.get_env(:board_live, :repo_root, ".")
    Path.join(root, "data/board.db")
  end
end
