defmodule BoardLive.Health do
  @moduledoc """
  What this app knows about its own liveness, and the one place that decides it.

  Two callers, one judgement. `snapshot/0` is read by
  BoardLiveWeb.HealthController for `/api/health`, and by the GenServer below
  on a timer. Having the endpoint and the timer share a function is the point:
  two copies of "what counts as healthy" drift, and then the dashboard and the
  alert disagree about whether anything is wrong.

  WHY FRAMES AND NOT ROWS. The obvious signal -- matched rows, or the archive
  file's mtime -- is slate-driven: a thin Tuesday legitimately produces nothing
  for hours, so any check built on it needs a grace period measured in hours
  before it dares call anything wrong. Frames are heartbeat-driven. The upstream
  sends one every 30 seconds whether or not a single game exists, which is
  exactly why ParlaySocket's @silence_timeout_ms is 75s. Judging on frame age
  turns a two-hour maybe into a sub-minute certainty.

  WHAT THIS DELIBERATELY DOES NOT DO: decide to alert a human. A process cannot
  report its own absence -- if this app is dead, so is anything inside it that
  might have complained. So the GenServer's whole job is to keep telling an
  EXTERNAL service that things are fine; when it stops saying so, that service
  raises the alarm. The judgement lives here because the data is here; the
  alerting lives off-box because it must survive this VM.
  """
  use GenServer
  require Logger

  alias BoardLive.ParlaySupervisor

  # Frames arrive every ~30s, so three missed heartbeats is silent enough to be
  # real and loose enough to survive one slow moment. Past @silence_timeout_ms
  # (75s) by construction: a socket this stale has already failed to force its
  # own reconnect, which is a stronger statement than "it has been quiet".
  @stale_frame_ms 95_000

  # A minute between pings. The external switch's own grace period is what
  # actually sets detection time; pinging faster only burns requests, and
  # pinging slower makes that grace period the floor.
  @interval_ms 60_000

  def start_link(_opts), do: GenServer.start_link(__MODULE__, :ok, name: __MODULE__)

  @doc "Where the dead man's switch lives, or nil when nobody has set one up."
  def deadman_url, do: System.get_env("DEADMAN_URL")

  @doc """
  Current health, as both the endpoint and the timer see it.

  ALL sports silent, not any. A single sport reconnecting is routine -- the
  socket forces that itself every 75 silent seconds -- so treating one quiet
  feed as an outage would raise alarms during normal operation, and an alarm
  that fires on normal operation is one that gets ignored. Every sport silent
  at once is the shape of a real failure, because they share one upstream and
  one key.
  """
  def snapshot do
    sports = Enum.map(ParlaySupervisor.sports(), &sport_health/1)
    streaming = Enum.filter(sports, & &1.streaming?)
    board = board_health()

    # BOARD AGE IS REPORTED, BUT DOES NOT SET THE STATUS. Both halves of a
    # match are visible here now -- the book feed and the PrizePicks line it
    # joins to -- because the board half does not stream and could go stale
    # while frames kept arriving.
    #
    # It deliberately does not flip the status, and that is not timidity. Board
    # staleness is a 26-HOUR condition: the board moves once a day, so there is
    # nothing a five-minute loop can usefully do about it that a daily check
    # cannot. run.watchdog's own check_board already owns that alert, under the
    # issue id `board_stale`, reading board_latest.jsonl's mtime.
    #
    # Raising it here too would mean two jobs judging one condition from two
    # different sources -- this reads board.db's MAX(updated), that reads a
    # file mtime -- on two different cadences. The moment they disagreed, the
    # fast job would raise the alert and the daily job would clear it, forever.
    # One condition, one owner; this one just makes the number visible.
    status = if streaming == [], do: :stalled, else: :ok

    %{
      status: status,
      sports: sports,
      sports_streaming: length(streaming),
      sports_total: length(sports),
      stale_frame_ms: @stale_frame_ms,
      board: board
    }
  end

  # 26 HOURS, matching run.watchdog's own BOARD_MAX_H rather than inventing a
  # second opinion. The board is rewritten once a day at 17:00, so anything
  # under ~24h is simply the normal trough between scrapes; past 26h a run has
  # been missed. Two checks disagreeing about when a board is stale is how you
  # get a dashboard and an alert that contradict each other.
  @board_stale_s 26 * 3600

  defp board_health do
    stats = BoardLive.Board.stats()
    age = stats.data_age_s

    %{
      players: stats.players,
      # Age of the DATA, not of the last reload -- Board re-reads every five
      # minutes, so "last reload" would always look fresh even if nothing had
      # written the board for a week.
      age_s: age,
      # nil means the age could not be read at all, which is its own kind of
      # broken and must not read as healthy.
      stale?: is_nil(age) or age > @board_stale_s,
      stale_after_s: @board_stale_s
    }
  catch
    # Board is a GenServer.call; if it is wedged this must still answer.
    :exit, _ ->
      %{players: nil, age_s: nil, stale?: true, stale_after_s: @board_stale_s}
  end

  defp sport_health(sport) do
    case BoardLive.ParlaySocket.stats(sport) do
      :not_running ->
        %{sport: sport, streaming?: false, connected?: false, last_frame_age_ms: nil,
          published_count: 0}

      stats ->
        age = stats.last_frame_age_ms

        %{
          sport: sport,
          # Connected is not enough. gun reports a connection the moment the
          # socket opens, before the websocket upgrade is accepted, so a link
          # can sit "connected" while delivering nothing at all.
          streaming?: is_integer(age) and age <= @stale_frame_ms,
          connected?: stats.connected?,
          last_frame_age_ms: age,
          published_count: stats.published_count
        }
    end
  end

  # ------------------------------------------------------------------ timer

  @impl true
  def init(:ok) do
    Process.send_after(self(), :tick, @interval_ms)
    {:ok, %{last_status: nil}}
  end

  @impl true
  def handle_info(:tick, state) do
    Process.send_after(self(), :tick, @interval_ms)
    status = snapshot().status

    # Logged only on CHANGE. A line a minute saying everything is fine is a log
    # nobody reads and a disk nobody wanted to spend; the transitions are the
    # part worth having a timestamp for.
    if status != state.last_status do
      Logger.info("BoardLive.Health: #{state.last_status || "start"} -> #{status}")
    end

    ping(status)
    {:noreply, %{state | last_status: status}}
  end

  def handle_info(_other, state), do: {:noreply, state}

  # /fail rather than simply going quiet when we KNOW we are unhealthy. Silence
  # would eventually be noticed too, but only after the switch's grace period
  # expires -- saying so outright turns a slow timeout into an immediate alert.
  # It also distinguishes "this box is broken" from "this box is gone", which
  # are different problems with different first moves.
  defp ping(status) do
    case deadman_url() do
      nil ->
        :ok

      url ->
        target = if status == :ok, do: url, else: String.trim_trailing(url, "/") <> "/fail"
        request(target)
    end
  end

  defp request(url) do
    # A failed ping must never take this process down. The switch treats
    # silence as a fault by design, so a network blip already means the right
    # thing downstream -- crashing here would turn a transient into a restart,
    # and restarts are not free.
    :httpc.request(:get, {String.to_charlist(url), []}, [{:timeout, 10_000}], [])
  rescue
    e -> Logger.warning("BoardLive.Health: ping failed (#{Exception.message(e)})")
  catch
    :exit, _ -> Logger.warning("BoardLive.Health: ping exited")
  else
    _ -> :ok
  end
end
