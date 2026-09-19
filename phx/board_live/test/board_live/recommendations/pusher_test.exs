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
end
