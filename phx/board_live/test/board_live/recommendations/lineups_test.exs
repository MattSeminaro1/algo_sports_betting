defmodule BoardLive.LineupsTest do
  @moduledoc """
  THE THIRD ANSWER IS THE POINT.

  "Is he playing" has three answers here, not two, and collapsing them is how
  this feature does damage rather than good:

    * :unknown must NOT mean benched. There is no NFL or CFB schedule client
      in this repo, so every football prop is unknowable -- treated as
      unconfirmed, the Sunday push empties itself.
    * :unknown must NOT mean confirmed either. Before lineups post, nothing
      is known, and claiming otherwise asserts evidence that does not exist.

  Only MLB, only once lineups are actually loaded, and only for a player
  absent from them, is :unconfirmed a real negative signal -- and that is the
  only case the push drops.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Lineups

  # do_status/3 is exercised through the public API against the live process,
  # which in `mix test` has an empty table (config/test.exs points repo_root
  # at the real data dir, but the GenServer is started and loads whatever is
  # there). The league logic is what matters and is deterministic either way.

  test "a league with no lineup feed is never unconfirmed" do
    for league <- ["NFL", "CFB", "NBA", "SOCCER", "EPL", nil] do
      refute Lineups.status("Anybody At All", league) == :unconfirmed,
             "#{inspect(league)} has no lineup feed and must not report a scratch"
    end
  end

  test "an unknown league answers :unknown, not a crash" do
    assert Lineups.status("Someone", "QUIDDITCH") == :unknown
  end

  test "a nil player is handled rather than raising" do
    assert Lineups.status(nil, "MLB") in [:unknown, :unconfirmed]
  end

  # The rows were written with shared/names.py's name_key, so the Elixir side
  # has to normalise identically or every lookup misses -- which reads as
  # "everyone is scratched" and would empty the push rather than erroring.
  describe "key/1 matches shared/names.py name_key" do
    test "downcases" do
      assert Lineups.key("Aaron Judge") == "aaron judge"
    end

    test "strips punctuation" do
      assert Lineups.key("J.P. Crawford") == "jp crawford"
      assert Lineups.key("Ronald Acuna Jr.") == "ronald acuna jr"
    end

    test "collapses whitespace" do
      assert Lineups.key("  Mike   Trout  ") == "mike trout"
    end

    test "an empty or nil name is empty, never a crash" do
      assert Lineups.key(nil) == ""
      assert Lineups.key("") == ""
    end
  end

  # THE WRITER AND THE READER MUST AGREE ON WHAT DAY IT IS.
  #
  # run/sync_lineups.py stamps game_date with Python's local date -- correct,
  # since an MLB slate belongs to a local day. Reading it with
  # Date.utc_today() disagreed from 19:00 local (00:00 UTC) until midnight:
  # Elixir asked for a date nothing had written, got zero rows, and every
  # player resolved to :unknown. Scratch detection was silently off for five
  # hours every evening -- exactly the window a night slate is bet in.
  test "the date read is the LOCAL one, matching what Python writes" do
    today = BoardLive.Lineups.local_today()

    assert today =~ ~r/^\d{4}-\d{2}-\d{2}$/

    local_now =
      DateTime.utc_now()
      |> BoardLive.LocalTime.to_local()
      |> NaiveDateTime.to_date()
      |> Date.to_iso8601()

    assert today == local_now
  end

  # The two differ for five hours a day; a test that only ran at midday would
  # pass against either implementation and prove nothing.
  test "local and UTC dates genuinely diverge in the evening" do
    evening_utc = ~U[2026-09-22 03:34:00Z]

    utc_date = evening_utc |> DateTime.to_date() |> Date.to_iso8601()

    local_date =
      evening_utc
      |> BoardLive.LocalTime.to_local()
      |> NaiveDateTime.to_date()
      |> Date.to_iso8601()

    assert utc_date == "2026-09-22"
    assert local_date == "2026-09-21", "Chicago is still on the previous day"
    refute utc_date == local_date
  end

  test "stats/0 answers even with nothing loaded" do
    s = Lineups.stats()
    assert is_integer(s.rows)
  end

  # A PROBABLE PITCHER IS ANNOUNCED LONG BEFORE THE BATTING ORDER, and teams
  # post at different times. Found live: the Yankees had exactly ONE row for
  # the day -- their starter -- so every Yankees hitter was absent from a
  # table that did contain rows, read as a confirmed scratch, and would have
  # been dropped from the push while nothing was actually known about them.
  #
  # Only a team whose HITTERS are posted can produce a real "not in the
  # lineup" answer.
  test "an absent player on a team with no batting order posted is :unknown" do
    # A team that certainly has no posted order in the test database.
    refute Lineups.status("Nobody At All", "MLB", "ZZZ") == :unconfirmed,
           "a scratch was asserted for a team that has posted nothing"
  end

  # Without a team we cannot ask the question, so we must not guess. :unknown
  # keeps the leg; :unconfirmed would remove it on no evidence.
  test "an absent player with no team given is :unknown, never a scratch" do
    refute Lineups.status("Nobody At All", "MLB", nil) == :unconfirmed
    refute Lineups.status("Nobody At All", "MLB") == :unconfirmed
  end
end
