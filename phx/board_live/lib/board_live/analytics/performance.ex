defmodule BoardLive.Performance do
  @moduledoc """
  The Performance tab: money in and money out of the PrizePicks account --
  deposits and withdrawals, and nothing else.

  DELIBERATELY NOT BETTING PERFORMANCE. Earlier versions of this tab showed
  stake-based profit, ROI, record and a by-entry-type breakdown. The user's
  answer to that (2026-09-16) was that the only thing that matters is what
  went in and what came out, and those numbers told a different story from
  the cash anyway: $568 of promos and bonuses turned a -$101 betting result
  into +$467 withdrawn over deposited. So the tab reports the cash, and the
  stake math is gone rather than kept around unused.

  Read-only against data/board.db's `transactions` table, the ledger that
  two writers keep current: BoardLive.Relay.Store.record_transactions/3,
  live off the browser extension, and prediction/pp_account.py, whose daily
  run re-fetches the ledger from PrizePicks and reconciles it (see
  last_reconcile/0). Only `kind` 'deposit' and 'withdrawal' rows are read;
  stakes, payouts and promos are not.

  MONTHS ARE CHICAGO MONTHS. Grouping used to be SQLite's
  strftime('%Y-%m', created_at), which is UTC -- so a deposit after 7 PM
  Central on the last day of a month landed in the next month, while every
  timestamp on the page said Central. Grouped here via BoardLive.LocalTime
  instead, the same conversion the page displays.

  WAL mode (shared/db.py opens board.db in WAL) is what makes reading this
  concurrently with Python's writer a supported thing to do. Query
  mechanics live in BoardLive.Sqlite.
  """
  alias BoardLive.{LocalTime, Sqlite}

  @money_columns ~w(txn_id kind amount_cents created_at method)a

  @doc """
  Every deposit and withdrawal, oldest first. One read that money_summary/1,
  money_by_month/1 and money_curve/1 all aggregate, so the tiles, chart and
  table can never be computed off different moments of a table that is
  written to live.
  """
  def money_rows do
    Sqlite.query(
      db_path(),
      """
      SELECT txn_id, kind, amount_cents, created_at, method
      FROM transactions
      WHERE kind IN ('deposit', 'withdrawal') AND created_at IS NOT NULL
      ORDER BY julianday(created_at)
      """,
      [],
      @money_columns
    )
  end

  @doc """
  Totals over `rows` (money_rows/0). `net_cents` is withdrawn minus
  deposited: positive means more has come out of the account than went in.
  """
  def money_summary(rows) do
    rows
    |> totals()
    |> Map.merge(%{
      first_at: rows |> List.first() |> then(&(&1 && &1.created_at)),
      last_at: rows |> List.last() |> then(&(&1 && &1.created_at))
    })
  end

  @doc """
  One row per Chicago calendar month that has any deposit or withdrawal,
  newest first.
  """
  def money_by_month(rows) do
    rows
    |> Enum.group_by(&LocalTime.format(&1.created_at, "%Y-%m"))
    |> Enum.reject(fn {month, _} -> month == "-" end)
    |> Enum.sort_by(fn {month, _} -> month end, :desc)
    |> Enum.map(fn {month, group} ->
      group |> totals() |> Map.merge(%{month: month, label: month_label(month)})
    end)
  end

  @doc """
  Running withdrawn-minus-deposited after every transaction, oldest first:
  `[%{i: 1, created_at: ..., kind: ..., amount_cents: ..., net_cents: ..., cum_cents: ...}]`.
  A withdrawal moves it up, a deposit moves it down. The tab's chart.
  """
  def money_curve(rows) do
    rows
    |> Enum.map_reduce(0, fn row, acc ->
      step = signed(row)
      {Map.merge(row, %{net_cents: step, cum_cents: acc + step}), acc + step}
    end)
    |> elem(0)
    |> Enum.with_index(1)
    |> Enum.map(fn {p, i} -> Map.put(p, :i, i) end)
  end

  defp signed(%{kind: "withdrawal", amount_cents: c}), do: c || 0
  defp signed(%{kind: "deposit", amount_cents: c}), do: -(c || 0)
  defp signed(_), do: 0

  defp totals(rows) do
    {deps, wds} = Enum.split_with(rows, &(&1.kind == "deposit"))
    deposited = deps |> Enum.map(&(&1.amount_cents || 0)) |> Enum.sum()
    withdrawn = wds |> Enum.map(&(&1.amount_cents || 0)) |> Enum.sum()

    %{
      deposited_cents: deposited,
      withdrawn_cents: withdrawn,
      n_deposits: length(deps),
      n_withdrawals: length(wds),
      net_cents: withdrawn - deposited
    }
  end

  # "YYYY-MM" -> "September 2026". Falls back to the raw key rather than
  # raising -- a display label is never worth crashing the tab over.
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
  `:performance_updated` on whenever the ledger or the daily check's result
  changes in board.db -- whoever wrote it.
  """
  def topic, do: "performance:updated"

  @doc """
  A cheap summary that changes whenever anything the tab shows does: the
  transactions table's row count and newest ingest_ts, and the newest
  account_batch run's id and status.

  WHY THIS EXISTS ALONGSIDE BoardLive.Relay.Store's own broadcast: that
  broadcast only fires for writes THIS VM makes. The daily reconciliation
  (`pp_account --daily`, a separate Python process) corrects rows from
  outside, and no in-VM message can announce those, so the Watcher compares
  this value once a second instead.

  ingest_ts, not COUNT(*) alone: a withdrawal captured `pending` and later
  corrected is an UPDATE that leaves the count unchanged. Both writers set
  ingest_ts on conflict, so an in-place correction moves MAX(ingest_ts).

  Each table is its own query so a missing `runs` table degrades that part
  to [] rather than blanking the whole fingerprint.
  """
  def fingerprint do
    path = db_path()

    [
      "SELECT COUNT(*), MAX(ingest_ts) FROM transactions",
      "SELECT run_id, status FROM runs WHERE job = 'account_batch' ORDER BY run_id DESC LIMIT 1"
    ]
    |> Enum.map(&Sqlite.query(path, &1, [], [:a, :b]))
  end

  @run_columns ~w(run_id started_ts ended_ts status error metrics)a

  @doc """
  The newest `account_batch` run -- the daily job that re-fetches the
  ledger from PrizePicks and reconciles it against what's stored
  (prediction/pp_account.py's daily/0, scheduled as "algo - account batch"
  at 09:00, also started from the tab's button via
  BoardLive.Performance.Reconcile). `nil` when it has never run.

  `metrics` is decoded from the JSON shared/runlog.py stores; its
  "reconcile" key is what the tab shows. Runs from before reconciliation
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
