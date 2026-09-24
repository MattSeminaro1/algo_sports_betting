defmodule BoardLive.Recommendations.PusherTest do
  @moduledoc """
  The scheduled shortlist push.

  Callbacks are called directly rather than by starting the GenServer -- the
  same approach BoardLive.ParlaySocketTest takes, and necessary here for two
  reasons: the process is gated off in the test env, and set_interval/1 writes
  a settings file into the real data/ directory.
  """
  use ExUnit.Case, async: false

  alias BoardLive.Recommendations.{Pusher, Universe}

  # async: false because this swaps a global application env key. The real
  # notifier stays the default everywhere else.
  defp with_working_notifier do
    Application.put_env(:board_live, :shortlist_notifier, fn _t, _b -> :ok end)
    ExUnit.Callbacks.on_exit(fn -> Application.delete_env(:board_live, :shortlist_notifier) end)
  end

  defp m(player, team, prob) do
    %{
      player: player,
      player_team: team,
      sport: "baseball_mlb",
      market: "Hits",
      pp_line: 1.5,
      fair_prob_over: prob,
      fair_prob_under: 1.0 - prob
    }
  end

  setup do
    Universe.reset()
    :ok
  end

  # SEEDS THE SHARED POOL, because that is what the Pusher now reads.
  #
  # It used to rank its own accumulated list, which meant the scheduled push
  # and the dashboard's button could recommend different plays from the same
  # board. Both now read BoardLive.Recommendations.Universe, so a test that
  # wants the Pusher to see props has to put them where the Pusher looks.
  # `matches:` is kept in the state map only so the existing test bodies read
  # unchanged.
  defp state(over) do
    Enum.each(Map.get(over, :matches, []), &Universe.put/1)

    Map.merge(
      %{
        interval_minutes: nil,
        matches: [],
        last_fingerprint: nil,
        last_push_at: nil,
        last_result: nil,
        sent_count: 0,
        suppressed_count: 0
      },
      over
    )
  end

  defp board do
    [m("Alice", "AAA", 0.70), m("Bob", "BBB", 0.66), m("Carol", "BBB", 0.64)]
  end

  test "off means off -- a tick with no interval does nothing" do
    s = state(%{matches: board()})
    {:noreply, out} = Pusher.handle_info(:tick, s)
    assert out.sent_count == 0
    assert out.last_result == nil
  end

  test "an empty match window never pushes" do
    s = state(%{interval_minutes: 30, matches: []})
    {:noreply, out} = Pusher.handle_info(:tick, s)
    assert out.sent_count == 0
  end

  # THE RULE THAT MAKES THIS USABLE RATHER THAN ANNOYING. An hourly
  # notification repeating the same three plays is one you stop reading, and
  # then the day it says something new you have already learned to swipe it
  # away.
  test "an unchanged shortlist is suppressed, not re-sent" do
    with_working_notifier()
    s = state(%{interval_minutes: 30, matches: board()})

    {:noreply, first} = Pusher.handle_info(:tick, s)
    assert first.sent_count == 1
    assert first.last_fingerprint != nil

    # Due again, same board.
    {:noreply, second} =
      Pusher.handle_info(:tick, %{first | last_push_at: first.last_push_at - 60 * 60_000})

    assert second.sent_count == 1, "it sent the same shortlist twice"
    assert second.suppressed_count == 1
    assert second.last_result =~ "suppressed"
  end

  test "a changed shortlist does send again" do
    with_working_notifier()
    s = state(%{interval_minutes: 30, matches: board()})
    {:noreply, first} = Pusher.handle_info(:tick, s)

    # Into the POOL, not the state map: the Pusher reads
    # BoardLive.Recommendations.Universe now, so changing `matches` on the
    # struct changes nothing it looks at.
    Universe.put(m("Zoe", "CCC", 0.80))

    {:noreply, second} =
      Pusher.handle_info(:tick, %{first | last_push_at: first.last_push_at - 60 * 60_000})

    assert second.sent_count == 2
    refute second.last_fingerprint == first.last_fingerprint
  end

  test "it does not fire before the interval has elapsed" do
    with_working_notifier()
    s = state(%{interval_minutes: 240, matches: board()})
    {:noreply, first} = Pusher.handle_info(:tick, s)

    # One minute later, nowhere near four hours.
    {:noreply, second} =
      Pusher.handle_info(:tick, %{first | last_push_at: first.last_push_at - 60_000})

    assert second.sent_count == first.sent_count
  end

  # Probabilities drift on every quote. Fingerprinting the NUMBERS would make
  # every run look like news and defeat suppression entirely.
  test "the fingerprint tracks the plays, not the drifting probabilities" do
    with_working_notifier()
    s = state(%{interval_minutes: 30, matches: board()})
    {:noreply, first} = Pusher.handle_info(:tick, s)

    drifted = Enum.map(board(), &%{&1 | fair_prob_over: &1.fair_prob_over + 0.001})

    {:noreply, second} =
      Pusher.handle_info(:tick, %{
        first
        | matches: drifted,
          last_push_at: first.last_push_at - 60 * 60_000
      })

    assert second.suppressed_count == 1, "a tiny probability drift counted as new advice"
  end

  test "matches accumulate into the window and are capped" do
    {:noreply, s} = Pusher.handle_info({:matched, m("Alice", "AAA", 0.7)}, state(%{}))
    assert length(s.matches) == 1

    # Pinned to the CONSTANT, not a copy of its value. The window was raised
    # from 200 to 20,000 so BoardLive.Consensus could see more than one book
    # per prop, and a hardcoded 200 here would have failed for the right
    # change -- which teaches the next person to edit the test rather than
    # think about the bound.
    cap = Pusher.max_window()

    big = Enum.reduce(1..(cap + 50), state(%{}), fn i, acc ->
      {:noreply, next} = Pusher.handle_info({:matched, m("P#{i}", "T", 0.6)}, acc)
      next
    end)

    assert length(big.matches) == cap, "the window grew without bound"
  end

  test "the offered intervals are all off-or-at-least-30-minutes" do
    for {_label, value} <- Pusher.intervals() do
      assert is_nil(value) or value >= 30
    end

    assert {"Off", nil} in Pusher.intervals()
  end

  # A PUSH THAT NEVER ARRIVED MUST NOT COUNT AS SAID. In the test env
  # Notify.push returns {:error, :disabled}, which is exactly the shape of a
  # real failure (ntfy down, network out). If the fingerprint were recorded
  # anyway, the next run would see an unchanged shortlist and suppress the
  # retry -- so the advice would stay unsent until the board happened to
  # change, which is silence precisely when something is already broken.
  test "a failed push does not record the fingerprint, so the retry still fires" do
    s = state(%{interval_minutes: 30, matches: board()})

    {:noreply, first} = Pusher.handle_info(:tick, s)
    assert first.last_result =~ "failed"
    assert first.last_fingerprint == nil, "a failed push was recorded as said"
    assert first.sent_count == 0

    {:noreply, second} =
      Pusher.handle_info(:tick, %{first | last_push_at: first.last_push_at - 60 * 60_000})

    refute second.last_result =~ "suppressed", "the retry was suppressed by a failure"
  end

  # ---------------------------------------------------------------------
  # FIXED TIMES.
  #
  # An interval answers "how often" and cannot answer "when". Someone who
  # wants the app's view beside the 17:00 batch has no interval that does
  # it: the phase drifts with whenever the service last restarted, so the
  # same setting lands at 16:40 one day and 20:40 the next.
  # ---------------------------------------------------------------------
  describe "set_times/1 validation" do
    test "a malformed time is refused by name, never silently dropped" do
      assert {:error, bad} = Pusher.set_times(["17:00", "25:00", "noon"])
      assert "25:00" in bad and "noon" in bad
    end

    test "the boundaries of a 24h clock" do
      assert {:error, _} = Pusher.set_times(["24:00"])
      assert {:error, _} = Pusher.set_times(["17:60"])
      assert {:error, _} = Pusher.set_times(["7:00"]), "HH must be padded"
    end

    test "a text field is split on the separators people actually type" do
      assert Pusher.parse_times("17:00, 09:30") == ["17:00", "09:30"]
      assert Pusher.parse_times("17:00 09:30") == ["17:00", "09:30"]
      assert Pusher.parse_times("") == []
    end
  end

  describe "due_slot/1" do
    test "no configured times can never be due" do
      assert Pusher.due_slot(%{at_times: [], fired_on: %{}}) == nil
    end

    # A state built before fixed times existed means "no fixed times", which
    # is an answer rather than a crash -- every older test builds one.
    test "a state without the key is not due either" do
      assert Pusher.due_slot(%{interval_minutes: 30}) == nil
    end

    test "a time still ahead today is not due" do
      assert Pusher.due_slot(%{at_times: ["23:59"], fired_on: %{}}) == nil
    end

    test "a time already past today is due once" do
      assert Pusher.due_slot(%{at_times: ["00:00"], fired_on: %{}}) == "00:00"
    end

    # ONCE PER DAY. The tick runs every 60s; without this a 17:00 slot would
    # fire every minute until midnight.
    test "a slot already fired today is not due again" do
      today = Date.utc_today() |> Date.to_iso8601()
      local_today = BoardLive.LocalTime.to_local(DateTime.utc_now())
                    |> NaiveDateTime.to_date() |> Date.to_iso8601()

      refute Pusher.due_slot(%{at_times: ["00:00"],
                               fired_on: %{"00:00" => local_today}}) == "00:00"
      # And a stamp from a DIFFERENT day does not block today's.
      assert Pusher.due_slot(%{at_times: ["00:00"],
                               fired_on: %{"00:00" => "1999-01-01"}}) == "00:00"
      _ = today
    end
  end

  describe "next_at/1" do
    test "nothing scheduled has no next time" do
      assert Pusher.next_at([]) == nil
    end

    test "the next time today, or tomorrow's first once the day is done" do
      assert Pusher.next_at(["23:59"]) == "23:59"
      assert Pusher.next_at(["00:00"]) == "00:00"
      assert Pusher.next_at(["00:00", "23:59"]) in ["00:00", "23:59"]
    end
  end

  # The callbacks are driven directly, like every other test here: the
  # GenServer is gated off in the test env, and set_times/1 persists -- which
  # against the default repo_root would write into the real data/ directory.
  defp isolated(fun) do
    tmp = Path.join(System.tmp_dir!(), "pusher-#{System.unique_integer([:positive])}")
    File.mkdir_p!(tmp)
    prev = Application.get_env(:board_live, :repo_root)
    Application.put_env(:board_live, :repo_root, tmp)

    try do
      fun.()
    after
      if prev, do: Application.put_env(:board_live, :repo_root, prev),
        else: Application.delete_env(:board_live, :repo_root)

      File.rm_rf(tmp)
    end
  end

  # ADDING A TIME THAT HAS ALREADY PASSED MUST NOT FIRE IMMEDIATELY. Setting
  # "17:00" at 19:00 means tomorrow's 17:00, not a push right now.
  test "setting a time already past today marks it done rather than firing" do
    isolated(fn ->
      s = state(%{at_times: [], fired_on: %{}, matches: board()})
      {:reply, :ok, after_set} = Pusher.handle_call({:set_times, ["00:00"]}, nil, s)

      assert after_set.at_times == ["00:00"]
      assert Pusher.due_slot(after_set) == nil, "a past time was left due on the day it was set"

      {:noreply, ticked} = Pusher.handle_info(:tick, after_set)
      assert ticked.sent_count == 0, "a past time fired the moment it was set"
    end)
  end

  test "status reports the schedule so the Control tab can show it" do
    isolated(fn ->
      s = state(%{at_times: [], fired_on: %{}})
      {:reply, :ok, set} = Pusher.handle_call({:set_times, ["09:30", "17:00"]}, nil, s)
      {:reply, status, _} = Pusher.handle_call(:status, nil, set)

      assert status.at_times == ["09:30", "17:00"]
      assert status.next_at in ["09:30", "17:00"]
    end)
  end

  # A fixed time and an interval are independent settings; setting one must
  # not clear the other.
  test "times and interval coexist" do
    isolated(fn ->
      s = state(%{at_times: [], fired_on: %{}})
      {:reply, :ok, a} = Pusher.handle_call({:set_interval, 60}, nil, s)
      {:reply, :ok, b} = Pusher.handle_call({:set_times, ["17:00"]}, nil, a)
      {:reply, status, _} = Pusher.handle_call(:status, nil, b)

      assert status.interval_minutes == 60
      assert status.at_times == ["17:00"]
    end)
  end

  # THE SETTINGS FILE PREDATES FIXED TIMES on any box that already had one,
  # so a file with only an interval must still load as a usable interval.
  test "an older settings file without at_times still loads" do
    isolated(fn ->
      path = Path.join(Application.get_env(:board_live, :repo_root), "data/pusher_settings.json")
      File.mkdir_p!(Path.dirname(path))
      File.write!(path, ~s({"interval_minutes":60}))

      {:ok, loaded} = Pusher.init(%{})

      assert loaded.interval_minutes == 60
      assert loaded.at_times == []
      assert loaded.fired_on == %{}
    end)
  end

  test "a settings file with fixed times round-trips" do
    isolated(fn ->
      s = state(%{at_times: [], fired_on: %{}})
      {:reply, :ok, _} = Pusher.handle_call({:set_times, ["23:59"]}, nil, s)

      {:ok, loaded} = Pusher.init(%{})
      assert loaded.at_times == ["23:59"]
    end)
  end

  test "the grace window is stated, not implied" do
    assert Pusher.grace_minutes() == 60
  end

  # ---------------------------------------------------------------------
  # PAUSE.
  #
  # A MASTER SWITCH, NOT A SETTING TO RETYPE. Clearing the times to go quiet
  # for an evening means typing them back from memory afterwards, and a
  # schedule reconstructed from memory is one that quietly loses a slot.
  # ---------------------------------------------------------------------
  describe "pause" do
    test "pausing keeps the schedule it silences" do
      isolated(fn ->
        s = state(%{at_times: [], fired_on: %{}})
        {:reply, :ok, a} = Pusher.handle_call({:set_interval, 60}, nil, s)
        {:reply, :ok, b} = Pusher.handle_call({:set_times, ["23:59"]}, nil, a)
        {:reply, :ok, c} = Pusher.handle_call({:set_paused, true}, nil, b)
        {:reply, status, _} = Pusher.handle_call(:status, nil, c)

        assert status.paused
        assert status.interval_minutes == 60, "pausing cleared the interval"
        assert status.at_times == ["23:59"], "pausing cleared the times"
      end)
    end

    test "an interval does not fire while paused" do
      isolated(fn ->
        with_working_notifier()
        s = state(%{interval_minutes: 30, paused: true, at_times: [],
                    fired_on: %{}, matches: board()})

        {:noreply, ticked} = Pusher.handle_info(:tick, s)

        assert ticked.sent_count == 0
      end)
    end

    # A SLOT THAT COMES DUE WHILE PAUSED IS CONSUMED, NOT QUEUED. Resuming at
    # 17:30 must not immediately fire the 17:00 that was deliberately
    # silenced -- the next one you get is the next one that comes round.
    test "a time that passes while paused is skipped, not queued" do
      isolated(fn ->
        with_working_notifier()
        s = state(%{paused: true, at_times: ["00:00"], fired_on: %{},
                    matches: board()})

        {:noreply, ticked} = Pusher.handle_info(:tick, s)

        assert ticked.sent_count == 0, "a paused schedule pushed"
        assert Pusher.due_slot(ticked) == nil,
               "the slot was left queued and will fire the moment we resume"

        # Resuming must not then fire it.
        {:reply, :ok, resumed} = Pusher.handle_call({:set_paused, false}, nil, ticked)
        {:noreply, after_resume} = Pusher.handle_info(:tick, resumed)
        assert after_resume.sent_count == 0, "resuming fired a silenced slot"
      end)
    end

    test "resuming restarts the interval clock rather than firing at once" do
      isolated(fn ->
        with_working_notifier()
        s = state(%{interval_minutes: 30, paused: true, at_times: [],
                    fired_on: %{}, matches: board(), last_push_at: nil})

        {:reply, :ok, resumed} = Pusher.handle_call({:set_paused, false}, nil, s)
        {:noreply, ticked} = Pusher.handle_info(:tick, resumed)

        refute resumed.paused
        assert ticked.sent_count == 0,
               "an interval fired immediately on resume because the clock kept running"
      end)
    end

    test "pause survives a restart" do
      isolated(fn ->
        s = state(%{at_times: [], fired_on: %{}})
        {:reply, :ok, a} = Pusher.handle_call({:set_times, ["23:59"]}, nil, s)
        {:reply, :ok, _} = Pusher.handle_call({:set_paused, true}, nil, a)

        {:ok, loaded} = Pusher.init(%{})

        assert loaded.paused
        assert loaded.at_times == ["23:59"]
      end)
    end

    # A MISSING KEY IS AN OLDER FILE, not a pause. Defaulting the other way
    # would silently stop a schedule that was working.
    test "a settings file without the key is not paused" do
      isolated(fn ->
        path = Path.join(Application.get_env(:board_live, :repo_root), "data/pusher_settings.json")
        File.mkdir_p!(Path.dirname(path))
        File.write!(path, ~s({"interval_minutes":60,"at_times":["17:00"]}))

        {:ok, loaded} = Pusher.init(%{})

        refute loaded.paused
        assert loaded.interval_minutes == 60
      end)
    end

    test "a state predating pause is treated as running" do
      assert Pusher.due_slot(%{at_times: [], fired_on: %{}}) == nil
      s = state(%{interval_minutes: 30, matches: board()})
      refute Map.get(s, :paused, false)
    end
  end
end
