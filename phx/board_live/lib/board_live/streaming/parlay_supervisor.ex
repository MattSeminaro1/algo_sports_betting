defmodule BoardLive.ParlaySupervisor do
  @moduledoc """
  Supervises one BoardLive.ParlaySocket per sport.

  Deliberately a SMALL, fixed list to start -- not the ~40 sports
  run/stream.py's own MAX_STREAMS allows on this key. This is the first time
  this app has ever opened a live connection on a freshly dedicated key;
  proving 4 sports work correctly (right protocol, right reconnect
  behavior, no fighting the cap) before dialing anywhere near 40 is the same
  judgment call as landing ParlayProtocol tested-but-unwired last session
  rather than rushing straight to a live socket. Mirrors run/stream.py's own
  DEFAULT_SPORTS -- the set its own author already chose as a sane default
  before board-driven sport selection existed.

  Extending this to more sports later is a one-line change to @sports, not
  a redesign -- each is an independent, independently-reconnecting process.
  """
  use Supervisor

  @sports ~w(baseball_mlb americanfootball_nfl americanfootball_ncaaf basketball_nba)

  def sports, do: @sports

  def start_link(_opts), do: Supervisor.start_link(__MODULE__, :ok, name: __MODULE__)

  @impl true
  def init(:ok) do
    children = Enum.map(@sports, &BoardLive.ParlaySocket.child_spec/1)
    Supervisor.init(children, strategy: :one_for_one)
  end

  @doc """
  Turn one sport's live connection off -- for the control panel. Plain
  Supervisor.terminate_child/2 works here even though this isn't a
  DynamicSupervisor: the child spec was registered at init (fixed list,
  see @sports), and terminate_child stops that specific child while the
  supervisor keeps remembering its spec, ready for start_sport/1 to bring
  it back. Idempotent: terminating an already-stopped child is a no-op
  {:error, :not_found} that this treats as success.
  """
  def stop_sport(sport) when sport in @sports do
    case Supervisor.terminate_child(__MODULE__, {BoardLive.ParlaySocket, sport}) do
      :ok -> :ok
      {:error, :not_found} -> :ok
    end
  catch
    :exit, _ -> :ok
  end

  @doc "Turn a stopped sport's connection back on."
  def start_sport(sport) when sport in @sports do
    case Supervisor.restart_child(__MODULE__, {BoardLive.ParlaySocket, sport}) do
      {:ok, _pid} -> :ok
      {:error, :running} -> :ok
      other -> other
    end
  catch
    :exit, _ -> :ok
  end

  @doc """
  true if the sport's connection is currently on (whether or not connected
  yet). false, not a crash, when the supervisor itself isn't running at all
  -- config :board_live, :start_parlay_stream, false (config/test.exs), or a
  machine with no PARLAY_API_KEY.
  """
  def running?(sport) do
    __MODULE__
    |> Supervisor.which_children()
    |> Enum.any?(fn {id, pid, _type, _mods} ->
      id == {BoardLive.ParlaySocket, sport} and is_pid(pid)
    end)
  catch
    :exit, _ -> false
  end

  @doc """
  true UNLESS this supervisor is actually running and this specific sport
  was explicitly stopped. Different from running?/1 on purpose: when the
  supervisor isn't running at all (no key, config disabled), there is no
  per-sport on/off state to defer to, so BoardLive.Replay's fallback should
  show every sport rather than have every sport read as "disabled" just
  because there's no live-stream control plane at all.

  running?(sport) alone would give the wrong answer here: on a machine
  with no live infrastructure, running?/1 always returns false (nothing is
  running, full stop), which would make Replay's filter treat "no live
  infra" identically to "user turned this sport off" and silently drop
  every replayed row -- the opposite of what the fallback exists for.
  """
  def enabled?(sport) do
    case Process.whereis(__MODULE__) do
      nil -> true
      _pid -> running?(sport)
    end
  end
end
