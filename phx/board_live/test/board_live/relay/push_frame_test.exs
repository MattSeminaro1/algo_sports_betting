defmodule BoardLive.Relay.PushFrameTest do
  @moduledoc """
  Parsing PrizePicks' websocket deltas.

  The envelope below is a REAL frame, copied from
  data/pickem_capture/capture_20260915_054418.jsonl rather than invented, so
  this test fails if the site changes shape instead of passing against a
  fiction that agrees with the parser.

  Why this module exists at all: the relay read only `GET /projections`, which
  returns one league -- whatever the tab is showing. The websocket pushes
  deltas for everything (9,606 distinct ids across fourteen leagues in a single
  measured session) and was being captured to disk and ignored.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Relay.PushFrame

  @real_push ~s({"push":{"channel":"projection","pub":{"data":{"value":{"id":"14832182","in_game":false,"is_live":false,"line_score":1.5,"score":{"score":0.0,"is_off_the_board":false},"start_time":"2026-09-15T12:00:00-04:00","status":"pre_game","odds_type":"demon","allowed_wager_types":"over","updated_at":"2026-09-15T01:43:58.686-04:00"}}}}})

  test "reads id, line and status from a real projection push" do
    assert %{id: "14832182", line: 1.5, status: "pre_game"} =
             PushFrame.line_change(@real_push)
  end

  test "the id is a string even when the payload sends a number" do
    # board.projection_id is TEXT; a delta arriving as an integer would silently
    # match nothing at all if passed through unconverted.
    raw = ~s({"push":{"channel":"projection","pub":{"data":{"value":{"id":998,"line_score":2.5}}}}})
    assert %{id: "998"} = PushFrame.line_change(raw)
  end

  test "ignores the game channel" do
    # Same envelope, different channel -- 16,939 of these in one session. They
    # carry team and schedule data, not lines, and must not reach the board.
    raw = ~s({"push":{"channel":"game","pub":{"data":{"value":{"game_id":"SCR_game_x","line_score":1.5}}}}})
    assert PushFrame.line_change(raw) == nil
  end

  test "ignores Centrifugo's own protocol frames" do
    for raw <- [~s({"id":1,"connect":{"client":"abc"}}), ~s({"id":2,"subscribe":{}}), "{}", "[]"] do
      assert PushFrame.line_change(raw) == nil, "should ignore: #{raw}"
    end
  end

  test "a push with no line_score is not a line change" do
    # Status-only pushes exist (a projection going in_game). Treating a missing
    # line as 0 would write a real 0.0 line over a real one.
    raw = ~s({"push":{"channel":"projection","pub":{"data":{"value":{"id":"1","status":"in_game"}}}}})
    assert PushFrame.line_change(raw) == nil
  end

  test "status is nil rather than empty when absent" do
    raw = ~s({"push":{"channel":"projection","pub":{"data":{"value":{"id":"1","line_score":3.5}}}}})
    assert %{status: nil} = PushFrame.line_change(raw)
  end

  test "never raises on anything a live socket might deliver" do
    # This runs on every frame of a socket that pushed 53,000 in one session.
    for raw <- ["", "not json", "null", "[1,2,3]", ~s({"push":null}), ~s({"push":{"channel":"projection"}})] do
      assert PushFrame.line_change(raw) == nil, "should survive: #{inspect(raw)}"
    end

    assert PushFrame.line_change(nil) == nil
    assert PushFrame.line_change(123) == nil
  end
end
