defmodule BoardLive.Performance.Reconcile do
  @moduledoc """
  The Performance tab's "Run check now" button: starts the same daily
  reconciliation job the schedule runs at 09:00.

  WHY IT TRIGGERS THE SCHEDULED TASK INSTEAD OF RUNNING PYTHON ITSELF.
  The check has to fetch PrizePicks' ledger through the headed,
  DataDome-trusted Chrome profile (see the Docs tab), which needs a real
  desktop. This app runs as a Windows service under LocalSystem, in
  session 0, which has none -- and run_account.cmd's own header records
  what launching that Chrome without a desktop does: it draws a captcha
  and poisons .browser_profile. `schtasks /run` hands the job to
  "algo - account batch", which is configured Interactive-only as the
  signed-in user, so it runs exactly as the 09:00 run does.

  Two properties come free from that task definition and are relied on
  here rather than re-implemented: MultipleInstancesPolicy=IgnoreNew (a
  second click while a run is going does nothing), and the job's own
  runlog row (shared/runlog.py), which BoardLive.Performance.last_reconcile/0
  reads back -- so the button's result shows up the same way the
  scheduled run's does, and on every open tab via
  BoardLive.Performance.Watcher.

  Known limit, stated rather than hidden: if nobody is logged in to
  Windows, the task is accepted but cannot start (no interactive session
  to run in). The tab shows the request time, and no new run appearing
  after it is the signal.

  The runner is swappable (`config :board_live, :reconcile_runner`) so
  the test suite never starts the real job.
  """

  @task "\\algo - account batch"

  @doc "The Task Scheduler task this starts."
  def task_name, do: Application.get_env(:board_live, :reconcile_task, @task)

  @doc """
  Asks Task Scheduler to start the reconciliation now. `{:ok, output}` means
  the request was accepted, not that the check has finished -- its result
  arrives later, through the runs table.
  """
  def run_now do
    runner = Application.get_env(:board_live, :reconcile_runner, &schtasks_run/1)
    runner.(task_name())
  end

  @doc false
  def schtasks_run(task) do
    case System.cmd("schtasks", ["/run", "/tn", task], stderr_to_stdout: true) do
      {out, 0} -> {:ok, String.trim(out)}
      {out, code} -> {:error, "schtasks exited #{code}: #{String.trim(out)}"}
    end
  rescue
    e -> {:error, Exception.message(e)}
  end

  # Task Scheduler's own ExecutionTimeLimit for this task is PT2H. A
  # 'running' row older than that is an orphan (runlog's start row from a
  # run killed by a reboot), not a run in progress -- and must not disable
  # the button forever.
  @max_run_s 2 * 60 * 60

  @doc """
  True when `run` (a BoardLive.Performance.last_reconcile/0 result) is a
  check genuinely still in progress.
  """
  def in_progress?(run, now_s \\ System.os_time(:second))

  def in_progress?(%{status: "running", started_ts: started}, now_s) when is_number(started),
    do: now_s - started < @max_run_s

  def in_progress?(_, _), do: false
end
