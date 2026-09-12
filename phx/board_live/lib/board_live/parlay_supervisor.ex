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
end
