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

  # basketball_wnba ADDED 2026-09-19, and not on a hunch -- batch_pickem's
  # report was recommending WNBA legs this app could not see at all, because
  # nothing here was streaming that sport. The board carried 512 bettable WNBA
  # rows at the time.
  #
  # batch_pickem/league_markets.py had a standing question against it: the
  # feed's own market listing labelled `player_points` for basketball_wnba as
  # "Both Teams to Score 68+ Points and Winner", which would make it a GAME
  # market wearing a player key -- the shape that produces confident
  # recommendations from data that does not mean what it says. That note asked
  # for a per-row check once WNBA rows existed. Done: the rows are ordinary
  # two-sided player lines (Alyssa Thomas, Points, 14.5, -116/-115), 80 of 80
  # passed _usable, and 62 matchable pairs came out. The listing sample had
  # landed on a parlay. See that file for the full record.
  @sports ~w(baseball_mlb americanfootball_nfl americanfootball_ncaaf basketball_nba basketball_wnba)

  def sports, do: @sports

  def start_link(_opts), do: Supervisor.start_link(__MODULE__, :ok, name: __MODULE__)

  @impl true
  def init(:ok) do
    children = Enum.map(@sports, &BoardLive.ParlaySocket.child_spec/1)

    # RESTART INTENSITY SCALES WITH @sports, because these children are NOT
    # independent. They all dial the same host with the same key, so an
    # upstream problem does not fail one of them, it fails ALL of them inside
    # the same second.
    #
    # The default (3 restarts in 5 seconds) assumes uncorrelated failures and
    # is therefore guaranteed to be exceeded here by any shared outage: 4
    # sports crashing together is already 4 restarts. That is not theory --
    # on 2026-09-15 ParlayAPI returned HTTP 530 to every sport at once, this
    # supervisor gave up, and the escalation reached BoardLive.Supervisor,
    # which shut the entire application down. The socket bug that started it
    # is fixed, but "one upstream hiccup can kill the app" was the deeper
    # fault and would outlive that one bad message shape.
    #
    # Per sport rather than a flat number so that extending @sports -- which
    # the moduledoc above correctly calls a one-line change -- cannot silently
    # make the whole app more fragile. At 40 sports a flat 3 would be hopeless.
    Supervisor.init(children,
      strategy: :one_for_one,
      max_restarts: length(@sports) * 3,
      max_seconds: 60
    )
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
end
