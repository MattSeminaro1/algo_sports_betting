defmodule BoardLive.Recommendations.Pusher do
  @moduledoc """
  Sends the Recommendations shortlist to the phone on a schedule, without
  anyone having to be looking at the dashboard.

  WHY IT KEEPS ITS OWN MATCH WINDOW. The obvious implementation reuses what
  the Recommendations tab is showing -- but that list lives in a LiveView's
  assigns, is capped at 25 rows, and exists only while a browser is connected.
  A scheduled push whose data source is "a tab someone left open" would work
  perfectly in testing and send nothing at 3am. So this subscribes to
  BoardLive.Matcher's own topic and keeps its own rolling window, the same way
  the LiveView does, and is completely independent of whether anyone is
  watching.

  ONLY PUSHES WHEN THE SHORTLIST CHANGED, which is the difference between a
  feature and a nuisance. An hourly notification repeating the same three
  plays is one you stop reading by Thursday, and then the day it says something
  new you have already learned to swipe it away -- shared/alertstate.py exists
  in this repo for exactly that reason. So each run fingerprints the plays and
  a run that would say the same thing as last time says nothing instead.

  The manual "Push top 3" button is deliberately NOT routed through here. It
  pushes what you are looking at, honouring the sport filter you have set; this
  has no user to have a filter, so it considers every match. Same shortlist
  code, different inputs, and worth knowing they can differ.
  """
  use GenServer
  require Logger

  alias BoardLive.Recommendations.{Shortlist, Universe}

  @topic_check_ms 60_000
  # SIZED SO CONSENSUS CAN ACTUALLY SEE MORE THAN ONE BOOK.
  #
  # At 200 this held a few minutes of matches, and a given prop is re-quoted
  # by DIFFERENT books minutes apart -- so 99% of props arrived with a single
  # book and BoardLive.Consensus had nothing to corroborate against. Measured
  # on the live archive, share of props seen with 3+ books:
  #
  #      200 ->  1%      5,000 ->  6%     20,000 -> 18%
  #    1,000 ->  3%     10,000 -> 16%     40,000 -> 21%
  #
  # 20,000 is where it flattens. Staleness is NOT the cost it looks like:
  # Consensus keeps only the newest quote per book per prop and discards
  # anything past @max_quote_age_ms, so a bigger window adds books rather
  # than adding old numbers.
  @max_window 20_000
  @doc false
  def max_window, do: @max_window

  # Off, plus intervals that are defensible for something that interrupts you.
  # Nothing below 30 minutes: the board does not change fast enough to justify
  # it, and the shortlist would mostly be unchanged anyway (and so suppressed),
  # which is a lot of machinery to achieve silence.
  @intervals [
    {"Off", nil},
    {"Every 30 min", 30},
    {"Every hour", 60},
    {"Every 2 hours", 120},
    {"Every 4 hours", 240}
  ]

  def intervals, do: @intervals

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc "Current schedule and what it last did -- for the Control tab."
  def status, do: GenServer.call(__MODULE__, :status)

  @doc "nil to disable, or minutes between pushes. Persists across restarts."
  def set_interval(minutes) when is_nil(minutes) or is_integer(minutes) do
    GenServer.call(__MODULE__, {:set_interval, minutes})
  end

  @doc "How many matches the scheduler is currently holding -- for the UI."
  def window_size, do: GenServer.call(__MODULE__, :window_size)

  @impl true
  def init(_) do
    Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Matcher.topic())
    Process.send_after(self(), :tick, @topic_check_ms)

    {:ok,
     %{
       interval_minutes: load_interval(),
       matches: [],
       last_fingerprint: nil,
       last_push_at: nil,
       last_result: nil,
       sent_count: 0,
       suppressed_count: 0
     }}
  end

  @impl true
  def handle_call(:status, _from, state) do
    {:reply,
     %{
       interval_minutes: state.interval_minutes,
       last_push_at: state.last_push_at,
       last_result: state.last_result,
       sent_count: state.sent_count,
       suppressed_count: state.suppressed_count,
       window: length(state.matches)
     }, state}
  end

  def handle_call(:window_size, _from, state), do: {:reply, length(state.matches), state}

  def handle_call({:set_interval, minutes}, _from, state) do
    save_interval(minutes)
    # The clock restarts from the change, so setting "every hour" does not fire
    # immediately because an hour happened to have passed since boot.
    {:reply, :ok, %{state | interval_minutes: minutes, last_push_at: now_ms()}}
  end

  @impl true
  def handle_info({:matched, matched}, state) do
    {:noreply, %{state | matches: Enum.take([matched | state.matches], @max_window)}}
  end

  def handle_info(:tick, state) do
    Process.send_after(self(), :tick, @topic_check_ms)
    {:noreply, maybe_push(state)}
  end

  def handle_info(_other, state), do: {:noreply, state}

  defp maybe_push(%{interval_minutes: nil} = state), do: state
  defp maybe_push(%{matches: []} = state), do: state

  defp maybe_push(state) do
    due? =
      is_nil(state.last_push_at) or
        now_ms() - state.last_push_at >= state.interval_minutes * 60_000

    if due?, do: do_push(state), else: state
  end

  defp do_push(state) do
    # THE SHARED POOL, not this process's own rolling window. Both were
    # recency windows -- "the best of what streamed past recently" -- and the
    # dashboard's was 25 matches deep, so the button and the schedule could
    # recommend different things from the same board. See
    # BoardLive.Recommendations.Universe.
    shortlist = Shortlist.build(Universe.all())
    fingerprint = fingerprint(shortlist)

    cond do
      fingerprint == nil ->
        %{state | last_push_at: now_ms(), last_result: "nothing to send"}

      fingerprint == state.last_fingerprint ->
        # Same plays as last time. Saying so again is how a useful alert
        # becomes background noise.
        Logger.info("Recommendations.Pusher: unchanged since last push, suppressed")

        %{
          state
          | last_push_at: now_ms(),
            last_result: "unchanged -- suppressed",
            suppressed_count: state.suppressed_count + 1
        }

      true ->
        {title, body} = Shortlist.to_message(shortlist)

        case notifier().(title, body) do
          :ok ->
            Logger.info("Recommendations.Pusher: sent: #{title}")

            %{
              state
              | last_push_at: now_ms(),
                last_fingerprint: fingerprint,
                last_result: "sent: #{title}",
                sent_count: state.sent_count + 1
            }

          {:error, reason} ->
            # THE FINGERPRINT IS NOT RECORDED ON FAILURE, and that is the whole
            # point of splitting these branches. Storing it would mean a push
            # that never arrived -- ntfy down, network out -- counted as
            # "already said", so the next run would see an unchanged shortlist
            # and suppress the retry. The advice would then stay unsent until
            # the board happened to change, which is silence exactly when the
            # system is already broken.
            Logger.warning("Recommendations.Pusher: failed: #{inspect(reason)}")

            %{
              state
              | last_push_at: now_ms(),
                last_result: "failed: #{inspect(reason)}"
            }
        end
    end
  end

  # Injectable, the same way :reconcile_runner is for the Performance tab's
  # button. Suppression is the behaviour most worth testing here, and testing
  # it needs a push that SUCCEEDS -- which a test must never do for real. The
  # default is the real notifier, so production is not carrying a test seam
  # that could be left unset.
  defp notifier do
    Application.get_env(:board_live, :shortlist_notifier, &BoardLive.Notify.push/2)
  end

  # The PLAYS, not the numbers. Probabilities drift by a fraction on every
  # quote, so fingerprinting the EV would make every run look like news and
  # defeat the whole suppression rule. What matters is whether the advice
  # changed: same players, sides and lines means the same advice.
  defp fingerprint(%{plays: [], single: nil}), do: nil

  defp fingerprint(%{plays: plays} = shortlist) do
    legs =
      [Map.get(shortlist, :single) | Enum.flat_map(plays, & &1.legs)]
      |> Enum.reject(&is_nil/1)
      |> Enum.map(&"#{&1.player}|#{&1.side}|#{&1.pp_line}|#{&1.market}")

    :erlang.phash2(legs)
  end

  defp now_ms, do: System.monotonic_time(:millisecond)

  # Persisted so a service restart does not silently switch the schedule off --
  # a scheduler that forgets it was enabled is worse than one that was never
  # enabled, because you believe it is running.
  defp settings_path do
    Path.join(Application.get_env(:board_live, :repo_root, "."), "data/pusher_settings.json")
  end

  defp load_interval do
    with {:ok, body} <- File.read(settings_path()),
         {:ok, %{"interval_minutes" => m}} <- JSON.decode(body),
         true <- is_integer(m) do
      m
    else
      _ -> nil
    end
  rescue
    _ -> nil
  end

  defp save_interval(minutes) do
    path = settings_path()
    File.mkdir_p!(Path.dirname(path))
    File.write!(path, JSON.encode!(%{interval_minutes: minutes}))
  rescue
    e -> Logger.warning("Recommendations.Pusher: could not save settings (#{Exception.message(e)})")
  end
end
