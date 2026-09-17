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

  Streaming for writers outside this VM too (added 2026-09-16):
  fingerprint/0 is what BoardLive.Performance.Watcher polls so a
  correction made by the daily reconciliation (a separate Python process,
  whose result last_reconcile/0 reads back out of the runs table) reaches
  an open tab within a second -- this module itself is still just queries.

  WAL mode (shared/db.py opens board.db in WAL) is what makes reading this
  safely from a second process, concurrently with Python's own writer, a
  supported thing to do at all -- not a workaround.

  The actual query mechanics (open/prepare/bind/fetch, and the connection-
  lifecycle care that takes) live in BoardLive.Sqlite, shared with
  BoardLive.Board -- this module is the queries plus the pure profit
  aggregation over them (profit_summary/1 and friends).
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

  @pnl_columns ~w(month created_at result settled bet_cents won_cents game_mode legs)a

  @doc """
  Every entry with a created_at, oldest first, as the rows profit_summary/1,
  profit_by_month/1, profit_by_legs/1 and profit_curve/1 aggregate. One read
  shared by all four so the tiles, chart and tables can never be computed
  off different snapshots of a table that is being written to live.

  `month` uses the same strftime('%Y-%m', created_at) as
  deposits_by_month/0, so the combined month table lines both up on the
  same boundary.
  """
  def entry_rows do
    Sqlite.query(
      db_path(),
      """
      SELECT strftime('%Y-%m', created_at), created_at, result, settled,
             amount_bet_cents, amount_won_cents, game_mode, parlay_count
      FROM entries WHERE created_at IS NOT NULL
      ORDER BY julianday(created_at)
      """,
      [],
      @pnl_columns
    )
  end

  # The same split accountstore.pnl/0 makes, so this tab and the Python
  # side agree on every number:
  #   :counted  settled and not void -- a real bet, in profit and ROI
  #   :void     refunded/cancelled/void -- the stake came back; shown, not counted
  #   :open     not settled yet
  defp bucket(%{result: result, settled: settled}) do
    cond do
      BoardLive.Relay.Results.void?(result) -> :void
      settled == 1 -> :counted
      true -> :open
    end
  end

  defp net(row), do: (row.won_cents || 0) - (row.bet_cents || 0)

  @doc """
  Headline numbers over `rows` (entry_rows/0): profit and ROI on counted
  entries, record (a win is an entry that returned more than its stake --
  so a partial win or cash-out above stake counts, one below does not),
  open stake, and voids reported separately rather than dropped.
  """
  def profit_summary(rows) do
    %{counted: counted, void: void, open: open} =
      Map.merge(%{counted: [], void: [], open: []}, Enum.group_by(rows, &bucket/1))

    counted
    |> totals()
    |> Map.merge(%{
      open_n: length(open),
      open_stake_cents: open |> Enum.map(&(&1.bet_cents || 0)) |> Enum.sum(),
      void_n: length(void),
      void_cents: void |> Enum.map(&(&1.bet_cents || 0)) |> Enum.sum()
    })
  end

  defp totals(counted) do
    staked = counted |> Enum.map(&(&1.bet_cents || 0)) |> Enum.sum()
    returned = counted |> Enum.map(&(&1.won_cents || 0)) |> Enum.sum()
    wins = Enum.count(counted, &(net(&1) > 0))
    n = length(counted)

    %{
      n: n,
      wins: wins,
      losses: n - wins,
      hit_rate: if(n > 0, do: wins / n),
      staked_cents: staked,
      returned_cents: returned,
      net_cents: returned - staked,
      roi: if(staked > 0, do: (returned - staked) / staked)
    }
  end

  @doc """
  One row per calendar month, newest first, merging entry profit with
  deposits_by_month/0's money in/out. A month the ledger has no rows for
  carries `ledger: nil` -- the transactions table only reaches back as far
  as PrizePicks' ledger serves, and "no ledger data" must not render as
  "$0.00 deposited".
  """
  def profit_by_month(rows, deposit_months \\ deposits_by_month()) do
    ledger = Map.new(deposit_months, &{&1.month, &1})

    by_month =
      rows
      |> Enum.filter(&(&1.month && bucket(&1) == :counted))
      |> Enum.group_by(& &1.month)

    (Map.keys(by_month) ++ Map.keys(ledger))
    |> Enum.uniq()
    |> Enum.sort(:desc)
    |> Enum.map(fn month ->
      month
      |> then(&totals(Map.get(by_month, &1, [])))
      |> Map.merge(%{month: month, label: month_label(month), ledger: Map.get(ledger, month)})
    end)
  end

  @doc """
  Profit by game mode and number of legs, most-played first -- the
  question the month table can't answer: which kinds of entry actually
  make money.
  """
  def profit_by_legs(rows) do
    rows
    |> Enum.filter(&(bucket(&1) == :counted))
    |> Enum.group_by(&{&1.game_mode, &1.legs})
    |> Enum.map(fn {{mode, legs}, group} ->
      group |> totals() |> Map.merge(%{game_mode: mode, legs: legs})
    end)
    |> Enum.sort_by(&{-&1.n, &1.game_mode || "", &1.legs || 0})
  end

  @doc """
  Running total of profit across counted entries, in the order they were
  placed: `[%{i: 1, created_at: ..., cum_cents: ...}, ...]`. The chart
  on the Performance tab.
  """
  def profit_curve(rows) do
    rows
    |> Enum.filter(&(bucket(&1) == :counted))
    |> Enum.map_reduce(0, fn row, acc ->
      cum = acc + net(row)
      {%{created_at: row.created_at, net_cents: net(row), cum_cents: cum}, cum}
    end)
    |> elem(0)
    |> Enum.with_index(1)
    |> Enum.map(fn {p, i} -> Map.put(p, :i, i) end)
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

  @doc """
  The PubSub topic BoardLive.Performance.Watcher broadcasts
  `:performance_updated` on whenever anything this tab shows changes in
  board.db -- whoever wrote it.
  """
  def topic, do: "performance:updated"

  @doc """
  A cheap summary that changes whenever anything the Performance tab shows
  does: row counts plus the newest ingest/snapshot timestamps, and the
  newest account_batch run's id and status.

  WHY THIS EXISTS ALONGSIDE BoardLive.Relay.Store's own broadcast: that
  broadcast only fires for writes THIS VM makes. The daily reconciliation
  (`pp_account --daily`, a separate Python process -- see last_reconcile/0)
  corrects rows in the same tables from outside, and so does a manual
  `pp_account` poll. No in-VM message can announce those, so the Watcher
  compares this value once a second instead.

  ingest_ts, not COUNT(*) alone: the reconciliation's most important fix
  -- a withdrawal captured `pending` that has since completed -- is an
  UPDATE that leaves the count unchanged. Both writers set ingest_ts on
  conflict, so an in-place correction moves MAX(ingest_ts).

  Each table is its own query so one missing table (a scratch test DB, or
  a board.db from before `runs` existed) degrades that part to [] rather
  than blanking the whole fingerprint.
  """
  def fingerprint do
    path = db_path()

    [
      "SELECT COUNT(*), MAX(ingest_ts) FROM transactions",
      "SELECT COUNT(*), MAX(ts) FROM account_snapshots",
      "SELECT COUNT(*), MAX(ingest_ts) FROM entries",
      "SELECT run_id, status FROM runs WHERE job = 'account_batch' ORDER BY run_id DESC LIMIT 1"
    ]
    |> Enum.map(&Sqlite.query(path, &1, [], [:a, :b]))
  end

  @run_columns ~w(run_id started_ts ended_ts status error metrics)a

  @doc """
  The newest `account_batch` run -- the daily job that re-fetches the
  ledger from PrizePicks and reconciles it against what's stored
  (prediction/pp_account.py's daily/0, scheduled as "algo - account batch"
  at 09:00, also started from the Performance tab's button via
  BoardLive.Performance.Reconcile). `nil` when it has never run.

  `metrics` is decoded from the JSON shared/runlog.py stores; its
  "reconcile" key is what the tab shows (missing/changed/extra counts,
  failed months, lifetime deposits). Runs from before reconciliation
  existed have no such key -- shown as "no check recorded", never as a
  clean result.
  """
  def last_reconcile do
    db_path()
    |> Sqlite.query(
      """
      SELECT run_id, started_ts, ended_ts, status, error, metrics
      FROM runs WHERE job = 'account_batch' ORDER BY run_id DESC LIMIT 1
      """,
      [],
      @run_columns
    )
    |> case do
      [run] -> Map.update!(run, :metrics, &decode_metrics/1)
      _ -> nil
    end
  end

  defp decode_metrics(json) when is_binary(json) do
    case Jason.decode(json) do
      {:ok, %{} = m} -> m
      _ -> %{}
    end
  end

  defp decode_metrics(_), do: %{}

  defp db_path do
    root = Application.get_env(:board_live, :repo_root, ".")
    Path.join(root, "data/board.db")
  end
end
