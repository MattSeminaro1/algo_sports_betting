defmodule BoardLive.VmMonitor do
  @moduledoc """
  Reports the VM pathologies that precede a crash, rather than the crash.

  Everything else watching this app asks a binary question: is it up, are
  frames arriving, is the archive growing. All of those stay green through the
  failure mode that actually threatens a process meant to run for months --
  slow degradation. A gradual leak, a process whose heap keeps growing, GC
  pauses stretching from microseconds to seconds. By the time that trips a
  liveness check it is an OOM, and the useful evidence is whatever was
  happening twenty minutes earlier.

  `:erlang.system_monitor` is the BEAM telling on itself. It is already there,
  costs nothing when nothing is wrong, and needs no polling: the VM sends a
  message the moment a threshold is crossed.

  Logged, not alerted, and deliberately so. None of these is necessarily a
  fault -- a long GC during the first board index is expected, and a large heap
  on a socket mid-burst is normal. They are evidence, and their value is being
  in the log next to the thing that went wrong an hour later. Wiring them to
  ntfy would page about normal behaviour, which is how a signal gets muted and
  then ignored. `telemetry_poller` already samples memory and run-queue depth
  into LiveDashboard, but only ephemerally, in a page nobody is looking at when
  it matters; this ends up in data/logs/board_live.log with a timestamp.
  """
  use GenServer
  require Logger

  # 500ms of GC is not a hiccup on a machine whose whole job is a websocket
  # firehose -- it is half a second of frames queueing behind the collector.
  @long_gc_ms 500
  # NO :large_heap, and this was tried rather than assumed.
  #
  # Every DashboardLive mount legitimately carries ~150MB: it holds the indexed
  # board, several thousand players deep. At 48MB it fired constantly; at 200MB
  # it still fired on every ordinary mount in the test suite. There is no
  # threshold that separates "this process is big" from "this process is
  # leaking", because on this app the normal case IS big -- so the signal can
  # only ever be noise, and noise in a monitor is worse than an absent monitor
  # because you stop reading the lines around it.
  #
  # Growth over time is the question :large_heap looks like it answers and does
  # not. If that becomes worth watching, sample vm.memory into the metrics
  # table (run.sample_metrics already runs hourly) and look at the SHAPE --
  # a leak is a trend, and no single-sample threshold can see a trend.

  # ONE LINE PER PROCESS PER PATHOLOGY PER WINDOW, and this is not a nicety.
  #
  # :large_heap re-triggers on EVERY garbage collection while a process stays
  # above the threshold, not once when it crosses. A single LiveView holding a
  # big board produced dozens of identical warnings inside one millisecond
  # during an ordinary test run. Unthrottled, this module's failure mode is
  # filling data/logs with the same line -- a monitor that drowns the evidence
  # it exists to preserve, on a disk shared with the archive.
  @report_cooldown_ms 5 * 60 * 1000

  def start_link(_opts), do: GenServer.start_link(__MODULE__, :ok, name: __MODULE__)

  @impl true
  def init(:ok) do
    :erlang.system_monitor(self(), [
      {:long_gc, @long_gc_ms},
      :busy_port,
      :busy_dist_port
    ])

    {:ok, %{seen: %{}}}
  end

  @impl true
  def handle_info({:monitor, pid, kind, info}, state) do
    {:noreply, maybe_report(state, pid, kind, info)}
  end

  def handle_info(_other, state), do: {:noreply, state}

  defp maybe_report(state, pid, kind, info) do
    key = {pid, kind}
    now = System.monotonic_time(:millisecond)

    case state.seen[key] do
      last when is_integer(last) and now - last < @report_cooldown_ms ->
        state

      _ ->
        Logger.warning("VmMonitor: #{kind} in #{describe(pid)} -- #{detail(kind, info)}")
        # Pruned as we go: without this the map grows one entry per short-lived
        # process that ever tripped a threshold, which on a long-running node
        # is its own slow leak -- inside the module meant to catch those.
        seen =
          state.seen
          |> Map.put(key, now)
          |> Map.reject(fn {_k, t} -> now - t > @report_cooldown_ms * 2 end)

        %{state | seen: seen}
    end
  end

  # THE RAW TERM for anything with structure. An early version computed
  # "large heap 0MB" from a key it assumed was there and silently fell back to
  # a default when the lookup missed. A monitor whose whole job is to be
  # believed an hour after the fact must not round its own evidence down to
  # zero: inspect/1 cannot be wrong about the shape.
  defp detail(:long_gc, info), do: "#{Keyword.get(info, :timeout, "?")}ms"
  defp detail(_kind, info), do: inspect(info)

  # A bare pid is useless an hour later in a log file -- the process is long
  # gone and nothing maps it back. The registered name or initial call is what
  # makes the line actionable.
  defp describe(pid) when is_pid(pid) do
    case Process.info(pid, [:registered_name, :dictionary]) do
      nil ->
        "#{inspect(pid)} (dead)"

      info ->
        case info[:registered_name] do
          name when is_atom(name) and name != [] -> inspect(name)
          _ -> "#{inspect(pid)} #{inspect(initial_call(info))}"
        end
    end
  end

  defp describe(other), do: inspect(other)

  defp initial_call(info) do
    info[:dictionary][:"$initial_call"] || :unknown
  end
end
