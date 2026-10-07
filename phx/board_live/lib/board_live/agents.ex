defmodule BoardLive.Agents do
  @moduledoc """
  What the agent team is doing, and the two ways to tell it to do something.

  READING is just SQLite and the filesystem: `runs` carries a row per agent
  run (shared/runlog.py) and `data/agents/*.md` carries what each one wrote.
  Both are written by Python; nothing here writes either.

  INSTRUCTING shells out to `python -m agents`, and the two verbs are not
  equally dangerous, which is the whole reason this module is careful:

    * `ask` is SEALED. agents/runner.py routes every question through the
      read-only profile regardless of which agent is being asked -- three SQL
      tools over a `mode=ro` handle behind a keyword allowlist. So the free
      text box in the UI cannot do anything but produce a SELECT, and that is
      true by construction rather than by validation. It is the reason a
      question box is safe to put on a web page at all.

    * `run` can REWRITE THIS REPOSITORY. Four of the six agents hold write
      access, and a run may commit to main. The agent name is therefore
      dispatched from the registry list below and never from the request --
      the same rule run/agent_daemon.py applies to its TARGETS table, for the
      same reason: a name that arrives over the wire selects one of these or
      nothing at all.

  WHY NOT System.cmd DIRECTLY FOR `run`: because a run takes up to 25 minutes
  and a LiveView event handler must not block. Both verbs are spawned into a
  Task and the caller is messaged when it finishes; the UI reads progress out
  of the run log in the meantime, which is the same thing it would have to do
  after a reconnect anyway.
  """
  @root Path.expand("../../../..", __DIR__)

  # THE ONLY NAMES THAT CAN BE RUN. Mirrors AGENTS in agents/registry.py.
  # Duplicated deliberately rather than shelled out for: this list is a
  # security boundary, and a boundary that depends on parsing the output of
  # the thing it is guarding is not one. dashboard_live_test.exs asserts the
  # two stay in step.
  @agents ~w(analyst pm sre writer streaming)

  def known, do: @agents
  def known?(name), do: name in @agents

  @doc "Repo-relative root, so a test can point this at a fixture tree."
  def root, do: Application.get_env(:board_live, :repo_root, @root)

  @doc """
  One row per agent: what it is, when it last ran, what it cost, and whether
  it is running RIGHT NOW.

  "Running right now" is a row in `runs` with no `ended_ts`. That is also what
  an orphan looks like -- a process killed mid-flight leaves the same row
  forever -- so anything older than an hour is reported as stale rather than
  live. Showing a spinner for a run that died three days ago is worse than
  showing nothing, because it is the state you would act on.
  """
  def status do
    rows =
      BoardLive.Sqlite.query(
        db_path(),
        """
        SELECT job, status, started_ts, ended_ts, duration_s, error, metrics
        FROM runs
        WHERE job IN (#{Enum.map_join(@agents, ",", fn _ -> "?" end)})
        ORDER BY started_ts DESC
        """,
        @agents,
        [:job, :status, :started_ts, :ended_ts, :duration_s, :error, :metrics]
      )

    now = System.system_time(:second)

    Enum.map(@agents, fn name ->
      last = Enum.find(rows, &(&1.job == name))
      build_row(name, last, now)
    end)
  end

  defp build_row(name, nil, _now) do
    %{name: name, state: :never, age_h: nil, cost: nil, error: nil,
      seconds: nil, report: latest_report(name)}
  end

  defp build_row(name, last, now) do
    age_s = now - trunc(last.started_ts || now)

    %{
      name: name,
      state: state_of(last, now),
      age_h: Float.round(age_s / 3600, 1),
      cost: cost_of(last.metrics),
      seconds: last.duration_s && Float.round(last.duration_s, 0),
      error: last.error,
      report: latest_report(name)
    }
  end

  @doc """
  Which of the chip states one run row is in. PUBLIC and pure so a test can
  reach it: `status/0` reads the real `data/board.db`, and a test must not
  write to that to produce a row of a given status.

  THREE STATUSES END A RUN -- `ok`, `failed` and `declined` -- and this
  carried two until 2026-10-06. `declined` is a job that ran and REFUSED
  because a precondition it does not own was unmet (see
  shared/runlog.py::Run.decline); it fell through to `:ok`, so the Agents tab
  rendered a green chip and an age for a run that did nothing. That is the
  reading Run.decline calls the worse of the two wrong answers, in the surface
  a human actually looks at. coverage_audit could reach that status from
  2026-10-04 (a758e1a) and agents/runner.py's dirty-tree guard from
  2026-10-06, so both would have shown as success.
  """
  def state_of(%{status: status, started_ts: started, ended_ts: ended}, now) do
    age_s = now - trunc(started || now)
    running? = is_nil(ended) and status == "running"

    cond do
      # An unfinished row older than an hour is a corpse, not a live run.
      running? and age_s < 3600 -> :running
      running? -> :orphaned
      status == "failed" -> :failed
      status == "declined" -> :declined
      true -> :ok
    end
  end

  defp cost_of(nil), do: nil

  defp cost_of(json) do
    case Jason.decode(json) do
      {:ok, %{"cost_usd" => c}} when is_number(c) -> c
      _ -> nil
    end
  end

  @doc "The newest report an agent wrote, or nil."
  def latest_report(name) do
    dir = Path.join([root(), "data", "agents"])

    with {:ok, files} <- File.ls(dir),
         [newest | _] <-
           files
           |> Enum.filter(&String.starts_with?(&1, name <> "_"))
           |> Enum.filter(&String.ends_with?(&1, ".md"))
           |> Enum.sort(:desc) do
      %{name: newest, path: Path.join(dir, newest)}
    else
      _ -> nil
    end
  end

  def read_report(%{path: path}) do
    case File.read(path) do
      {:ok, body} -> body
      _ -> "(could not read the report)"
    end
  end

  def read_report(nil), do: nil

  @doc """
  Ask an agent a question. Always read-only -- see the moduledoc.

  Replies `{:agent_answer, name, {:ok, text} | {:error, text}}` to `pid`.
  """
  def ask(name, question, pid) when is_binary(question) do
    if known?(name) do
      spawn_cmd(pid, name, [python(), "-m", "agents", "ask", name, question])
    else
      send(pid, {:agent_answer, name, {:error, "unknown agent"}})
    end
  end

  @doc """
  Run an agent's standing task. THIS MAY COMMIT TO MAIN for a write agent.

  Replies `{:agent_answer, name, ...}` to `pid` when it finishes, which for a
  privileged agent can be twenty-five minutes later. The caller should be
  reading `status/0` in the meantime rather than waiting on this.
  """
  def run(name, pid) do
    if known?(name) do
      spawn_cmd(pid, name, [python(), "-m", "agents", "run", name])
    else
      send(pid, {:agent_answer, name, {:error, "unknown agent"}})
    end
  end

  defp spawn_cmd(pid, name, [exe | args]) do
    Task.start(fn ->
      result =
        try do
          case System.cmd(exe, args, cd: root(), stderr_to_stdout: true) do
            {out, 0} -> {:ok, out}
            {out, code} -> {:error, "exited #{code}\n#{out}"}
          end
        rescue
          e -> {:error, Exception.message(e)}
        end

      send(pid, {:agent_answer, name, result})
    end)
  end

  # The venv interpreter, not "python": a release running as a service has
  # whatever PATH the service manager gave it, and the system Python has none
  # of this project's dependencies. The failure would be an agent that reports
  # "no module named agents" and reads like the team being broken.
  defp python, do: Path.join([root(), ".venv", "Scripts", "python.exe"])

  defp db_path, do: Path.join([root(), "data", "board.db"])
end
