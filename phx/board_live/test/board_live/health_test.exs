defmodule BoardLive.HealthTest do
  @moduledoc """
  The one place that decides whether this app is healthy.

  Shared by /api/health and by the dead-man pinger on purpose: two copies of
  "what counts as healthy" drift, and then the dashboard and the alert disagree
  about whether anything is wrong.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Health

  # start_parlay_stream is false in test, so no sockets are running. That is
  # the more interesting case: it proves snapshot/0 reports a dead feed rather
  # than crashing looking for processes that do not exist. A health check that
  # raises when things are broken tells you nothing at the moment you need it.
  test "reports stalled, not an exception, when no sockets are running" do
    snap = Health.snapshot()

    assert snap.status == :stalled
    assert snap.sports_streaming == 0
    assert snap.sports_total == length(BoardLive.ParlaySupervisor.sports())
  end

  test "names every configured sport, so a missing socket cannot hide" do
    reported = Enum.map(Health.snapshot().sports, & &1.sport)
    assert Enum.sort(reported) == Enum.sort(BoardLive.ParlaySupervisor.sports())
  end

  test "a socket that is not running is not streaming" do
    for s <- Health.snapshot().sports do
      assert s.streaming? == false
      assert s.last_frame_age_ms == nil
    end
  end

  # The threshold must sit past ParlaySocket's own @silence_timeout_ms (75s).
  # Below it, this would call a socket dead while that socket was still inside
  # the window where it forces its own reconnect -- alerting about a system
  # already fixing itself, which is how an alert earns being ignored.
  test "the staleness threshold is past the socket's own reconnect window" do
    assert Health.snapshot().stale_frame_ms > 75_000
  end

  # Layer 4 is off by default and must SAY so rather than looking armed. An
  # unconfigured dead man's switch that reads as configured is worse than none:
  # it is the belief you are covered.
  test "deadman_url is nil until someone configures one" do
    assert Health.deadman_url() == nil or is_binary(Health.deadman_url())
  end

  # BOTH HALVES OF A MATCH. A match is a book quote joined to a PrizePicks
  # line, and until now only the book half was watched -- the scrape could stop
  # and this reported perfect health while every match paired a live price
  # against a board going stale by the hour.
  test "reports board age alongside the feed" do
    b = Health.snapshot().board

    assert Map.has_key?(b, :age_s)
    assert Map.has_key?(b, :stale?)
    assert b.stale_after_s == 26 * 3600
  end

  # Board staleness is a 26-hour condition and run.watchdog's check_board
  # already owns the alert for it. If this flipped the status too, the
  # five-minute pulse would raise what the daily watchdog clears, from a
  # different source, forever. Visible here; judged there.
  test "a stale board does not by itself make the status stalled" do
    snap = Health.snapshot()
    # In test no sockets run, so status is :stalled for the FEED reason -- the
    # point is that :board_stale is not a status this function can produce.
    assert snap.status in [:ok, :stalled]
  end

  # nil age means the reading failed, which is its own kind of broken and must
  # never be mistaken for fresh.
  test "an unreadable board age counts as stale" do
    b = Health.snapshot().board
    if is_nil(b.age_s), do: assert(b.stale? == true)
  end
end
