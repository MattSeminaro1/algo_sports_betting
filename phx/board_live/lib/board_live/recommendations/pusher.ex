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

  # FIXED TIMES, BECAUSE "EVERY 4 HOURS" IS NOT "AT 17:00".
  #
  # An interval answers "how often"; it cannot answer "when". Someone who
  # wants the app's view beside the 17:00 batch has no interval that does it
  # -- the phase drifts with whenever the service last restarted, so the same
  # setting lands at 16:40 one day and 20:40 the next.
  #
  # LOCAL TIME, not UTC. A slate belongs to a local evening, and this is the
  # same wall clock BoardLive.Lineups reads the board's dates on. UTC would
  # move the push an hour twice a year, in the direction nobody wants.
  @time_re ~r/^([01]\d|2[0-3]):([0-5]\d)$/

  # A MISSED SLOT IS NOT FIRED LATE FOREVER. If the service is down at 17:00
  # and starts at 17:20 the push is still useful; at 23:00 it is not, and
  # would arrive looking like a recommendation for games that have finished.
  # Beyond the grace window the slot is marked done for the day WITHOUT
  # pushing, which is the honest outcome -- silence rather than a stale alert.
  @grace_minutes 60
  def grace_minutes, do: @grace_minutes

  @doc """
  Times of day to push at, as "HH:MM" strings in local time.

  Independent of the interval: both may be set, either may be empty. Returns
  `{:ok, normalised}` or `{:error, bad}` naming every value it refused --
  silently dropping a typo would mean a push that never comes and no way to
  see why.
  """
  def set_times(times) when is_list(times) do
    {ok, bad} =
      times
      |> Enum.map(&String.trim(to_string(&1)))
      |> Enum.reject(&(&1 == ""))
      |> Enum.split_with(&Regex.match?(@time_re, &1))

    if bad == [] do
      try do
        GenServer.call(__MODULE__, {:set_times, Enum.sort(Enum.uniq(ok))})
      catch
        :exit, _ -> {:error, :unavailable}
      end
    else
      {:error, bad}
    end
  end

  @doc """
  Pause or resume every scheduled push, keeping the schedule itself.

  A MASTER SWITCH, NOT A SETTING TO RETYPE. Clearing the times to go quiet for
  an evening means typing them back from memory afterwards -- and a schedule
  reconstructed from memory is one that silently loses a slot. Pausing keeps
  both the interval and the times exactly as they are.

  A SLOT THAT COMES DUE WHILE PAUSED IS CONSUMED, NOT QUEUED. Resuming at
  17:30 must not immediately fire the 17:00 you deliberately silenced; the
  next one you get is the next one that comes round. Same reasoning as the
  grace window.
  """
  def set_paused(paused) when is_boolean(paused) do
    GenServer.call(__MODULE__, {:set_paused, paused})
  catch
    # THE DASHBOARD MUST SURVIVE A DEAD PUSHER. `status/0` has always caught
    # this; the setters did not, so a crashed scheduler would have taken the
    # Control tab down with it the moment anyone touched the control meant to
    # turn it off.
    :exit, _ -> {:error, :unavailable}
  end

  @doc "Parse a comma/space separated list into times, for the UI form."
  def parse_times(text) do
    text
    |> to_string()
    |> String.split([",", " ", ";"], trim: true)
    |> Enum.map(&String.trim/1)
    |> Enum.reject(&(&1 == ""))
  end

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc "Current schedule and what it last did -- for the Control tab."
  def status, do: GenServer.call(__MODULE__, :status)

  @doc "nil to disable, or minutes between pushes. Persists across restarts."
  def set_interval(minutes) when is_nil(minutes) or is_integer(minutes) do
    GenServer.call(__MODULE__, {:set_interval, minutes})
  catch
    :exit, _ -> {:error, :unavailable}
  end

  @doc "How many matches the scheduler is currently holding -- for the UI."
  def window_size, do: GenServer.call(__MODULE__, :window_size)

  @impl true
  def init(_) do
    Phoenix.PubSub.subscribe(BoardLive.PubSub, BoardLive.Matcher.topic())
    Process.send_after(self(), :tick, @topic_check_ms)

    settings = load_settings()

    {:ok,
     %{
       interval_minutes: settings.interval_minutes,
       at_times: settings.at_times,
       paused: settings.paused,
       # {"HH:MM" => "YYYY-MM-DD"} of slots already handled. Persisted, so a
       # restart at 17:05 does not re-fire a slot that already went at 17:00.
       fired_on: settings.fired_on,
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
       at_times: Map.get(state, :at_times) || [],
       paused: Map.get(state, :paused, false),
       next_at: next_at(Map.get(state, :at_times) || []),
       last_push_at: state.last_push_at,
       last_result: state.last_result,
       sent_count: state.sent_count,
       suppressed_count: state.suppressed_count,
       window: length(state.matches)
     }, state}
  end

  def handle_call(:window_size, _from, state), do: {:reply, length(state.matches), state}

  def handle_call({:set_interval, minutes}, _from, state) do
    state = %{state | interval_minutes: minutes, last_push_at: now_ms()}
    save_settings(state)
    # The clock restarts from the change, so setting "every hour" does not fire
    # immediately because an hour happened to have passed since boot.
    {:reply, :ok, state}
  end

  def handle_call({:set_paused, paused}, _from, state) do
    state = Map.put(state, :paused, paused)
    save_settings(state)
    # Resuming restarts the interval clock, so unpausing does not fire
    # immediately because four hours happened to pass while silenced.
    state = if paused, do: state, else: %{state | last_push_at: now_ms()}
    {:reply, :ok, state}
  end

  def handle_call({:set_times, times}, _from, state) do
    # A SLOT ALREADY PAST TODAY IS MARKED DONE, NOT FIRED. Adding "17:00" at
    # 19:00 must not push immediately -- the user asked for 17:00, and the
    # first one they meant is tomorrow's.
    today = local_date()
    now = local_hhmm()

    fired =
      Enum.reduce(times, state.fired_on, fn t, acc ->
        if t <= now, do: Map.put(acc, t, today), else: acc
      end)

    state = %{state | at_times: times, fired_on: Map.take(fired, times)}
    save_settings(state)
    {:reply, :ok, state}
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

  defp maybe_push(%{matches: []} = state), do: state

  defp maybe_push(state) do
    cond do
      Map.get(state, :paused, false) ->
        # CONSUME THE SLOT, DO NOT QUEUE IT. Resuming at 17:30 must not
        # immediately fire the 17:00 that was deliberately silenced, so a slot
        # that comes round while paused is marked done without pushing --
        # exactly what the grace window does to a slot that is merely late.
        case due_slot(state) do
          nil -> state
          slot -> consume_slot(state, slot)
        end

      true ->
        # FIXED TIMES ARE CHECKED FIRST AND ALWAYS, even when an interval is
        # also set: "at 17:00" is a promise about a moment, and an interval
        # that happened to fire at 16:58 must not swallow it.
        case due_slot(state) do
          nil -> if interval_due?(state), do: do_push(state), else: state
          slot -> fire_slot(state, slot)
        end
    end
  end

  defp consume_slot(state, slot) do
    Logger.info("Recommendations.Pusher: #{slot} passed while paused -- not sent")
    mark_fired(state, slot)
  end

  defp mark_fired(state, slot) do
    fired = Map.put(Map.get(state, :fired_on) || %{}, slot, local_date())
    state = Map.put(state, :fired_on, fired)
    save_settings(state)
    state
  end

  defp interval_due?(%{interval_minutes: nil}), do: false

  defp interval_due?(state) do
    is_nil(state.last_push_at) or
      now_ms() - state.last_push_at >= state.interval_minutes * 60_000
  end

  @doc false
  # The latest configured time that has come round today and not been handled.
  # Compared as "HH:MM" strings, which sort correctly because both sides are
  # zero-padded 24h.
  #
  # `Map.get` rather than `state.at_times`: a state built without the key --
  # every test predating fixed times, and any state restored from an older
  # settings file -- means "no fixed times", which is an answer, not a crash.
  def due_slot(state) do
    times = Map.get(state, :at_times) || []
    fired = Map.get(state, :fired_on) || %{}

    if times == [] do
      nil
    else
      today = local_date()
      now = local_hhmm()

      times
      |> Enum.filter(&(&1 <= now and Map.get(fired, &1) != today))
      |> Enum.sort()
      |> List.last()
    end
  end

  defp fire_slot(state, slot) do
    state = mark_fired(state, slot)

    if within_grace?(slot) do
      do_push(state)
    else
      # Marked done without pushing -- see @grace_minutes. Logged rather than
      # silent, because "my 17:00 push never came" needs an answer.
      Logger.info(
        "Recommendations.Pusher: skipped #{slot} -- more than " <>
          "#{@grace_minutes}m late, the slate it referred to has moved on"
      )

      state
    end
  end

  defp within_grace?(slot) do
    with [h, m] <- String.split(slot, ":"),
         {hh, ""} <- Integer.parse(h),
         {mm, ""} <- Integer.parse(m) do
      now = local_now()
      minutes_now = now.hour * 60 + now.minute
      minutes_now - (hh * 60 + mm) <= @grace_minutes
    else
      _ -> false
    end
  end

  @doc false
  # The next time a fixed slot will fire, as "HH:MM", or nil. For the UI, so
  # the Control tab can say when rather than only what.
  def next_at([]), do: nil

  def next_at(times) do
    now = local_hhmm()
    Enum.find(Enum.sort(times), &(&1 > now)) || List.first(Enum.sort(times))
  end

  defp local_now, do: BoardLive.LocalTime.to_local(DateTime.utc_now())

  defp local_date, do: local_now() |> NaiveDateTime.to_date() |> Date.to_iso8601()

  defp local_hhmm do
    now = local_now()

    String.pad_leading(Integer.to_string(now.hour), 2, "0") <>
      ":" <> String.pad_leading(Integer.to_string(now.minute), 2, "0")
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

  # EVERY FIELD READ SEPARATELY, so a file written before `at_times` existed
  # still yields a usable interval instead of falling through to defaults --
  # the settings file predates fixed times on any box that already had one.
  defp load_settings do
    raw =
      case File.read(settings_path()) do
        {:ok, body} ->
          case JSON.decode(body) do
            {:ok, %{} = m} -> m
            _ -> %{}
          end

        _ ->
          %{}
      end

    interval = raw["interval_minutes"]

    times =
      case raw["at_times"] do
        list when is_list(list) -> Enum.filter(list, &(is_binary(&1) and Regex.match?(@time_re, &1)))
        _ -> []
      end

    fired =
      case raw["fired_on"] do
        %{} = m -> for {k, v} <- m, is_binary(k) and is_binary(v), into: %{}, do: {k, v}
        _ -> %{}
      end

    %{
      interval_minutes: if(is_integer(interval), do: interval),
      at_times: Enum.sort(times),
      # NOT paused unless the file says so. A missing key is an older file,
      # and defaulting to paused would silently stop a schedule that was
      # working -- the failure nobody notices until they wonder why it is
      # quiet.
      paused: raw["paused"] == true,
      fired_on: fired
    }
  rescue
    _ -> %{interval_minutes: nil, at_times: [], paused: false, fired_on: %{}}
  end

  defp save_settings(state) do
    path = settings_path()
    File.mkdir_p!(Path.dirname(path))

    File.write!(
      path,
      JSON.encode!(%{
        interval_minutes: Map.get(state, :interval_minutes),
        at_times: Map.get(state, :at_times) || [],
        paused: Map.get(state, :paused, false),
        fired_on: Map.get(state, :fired_on) || %{}
      })
    )
  rescue
    e -> Logger.warning("Recommendations.Pusher: could not save settings (#{Exception.message(e)})")
  end
end
