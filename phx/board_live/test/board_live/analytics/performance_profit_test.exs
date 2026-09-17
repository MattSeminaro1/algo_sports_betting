defmodule BoardLive.PerformanceProfitTest do
  @moduledoc """
  The Performance tab's profit math. Pure functions over entry_rows/0-shaped
  maps, so no database is involved. The rules under test are
  accountstore.pnl()'s, checked on 2026-09-16 to agree to the cent on the
  real board.db (net -$96.08 over 383 counted entries, ROI -2.63%).
  """
  use ExUnit.Case, async: true

  alias BoardLive.Performance
  alias BoardLiveWeb.DashboardLive

  defp row(month, result, settled, bet, won, opts \\ []) do
    %{
      month: month,
      created_at: Keyword.get(opts, :at, "#{month}-01T12:00:00-04:00"),
      result: result,
      settled: settled,
      bet_cents: bet,
      won_cents: won,
      game_mode: Keyword.get(opts, :mode, "pickem"),
      legs: Keyword.get(opts, :legs, 2)
    }
  end

  defp rows do
    [
      row("2026-08", "won", 1, 1_000, 3_000),
      row("2026-08", "lost", 1, 2_000, 0),
      # Partial win below stake: counted, but not a "win" in the record.
      row("2026-09", "partial_win", 1, 1_000, 500, mode: "prizepools", legs: 3),
      # Void: the stake came back. Not a loss, not in ROI.
      row("2026-09", "refunded", 1, 5_000, 0),
      # Capitalized void must still be recognized (the case bug results.py documents).
      row("2026-09", "Cancelled", 1, 700, 0),
      row("2026-09", "pending", 0, 400, 0)
    ]
  end

  test "profit_summary excludes voids and open entries from profit and ROI" do
    s = Performance.profit_summary(rows())
    assert s.n == 3
    assert s.staked_cents == 4_000
    assert s.returned_cents == 3_500
    assert s.net_cents == -500
    assert_in_delta s.roi, -0.125, 1.0e-9
    assert {s.wins, s.losses} == {1, 2}
    assert {s.void_n, s.void_cents} == {2, 5_700}
    assert {s.open_n, s.open_stake_cents} == {1, 400}
  end

  test "profit_summary of nothing is zeros, not a crash or a divide-by-zero" do
    s = Performance.profit_summary([])
    assert s.n == 0 and s.net_cents == 0
    assert s.roi == nil and s.hit_rate == nil
  end

  test "profit_by_month merges ledger months, and a month without ledger data carries nil" do
    ledger = [%{month: "2026-09", deposited_cents: 10_000, withdrawn_cents: 0}]
    [sept, aug] = Performance.profit_by_month(rows(), ledger)

    assert sept.month == "2026-09" and sept.label == "September 2026"
    assert sept.net_cents == -500 and sept.ledger.deposited_cents == 10_000
    assert aug.net_cents == 0 + 3_000 - 3_000
    assert aug.ledger == nil
  end

  test "profit_by_month keeps a ledger-only month with no entries" do
    ledger = [%{month: "2026-10", deposited_cents: 500, withdrawn_cents: 0}]
    [oct | _] = Performance.profit_by_month(rows(), ledger)
    assert oct.month == "2026-10" and oct.n == 0
  end

  test "profit_by_legs groups by mode and legs, most-played first" do
    [first, second] = Performance.profit_by_legs(rows())
    assert {first.game_mode, first.legs, first.n} == {"pickem", 2, 2}
    assert {second.game_mode, second.legs, second.net_cents} == {"prizepools", 3, -500}
  end

  test "profit_curve is a running total over counted entries only" do
    curve = Performance.profit_curve(rows())
    assert Enum.map(curve, & &1.cum_cents) == [2_000, 0, -500]
    assert Enum.map(curve, & &1.i) == [1, 2, 3]
  end

  describe "chart geometry" do
    test "the zero line is always a gridline, even when every point is positive" do
      geo =
        DashboardLive.profit_chart_geometry([
          %{i: 1, created_at: "2026-09-01", cum_cents: 5_000, net_cents: 5_000}
        ])

      assert Enum.any?(geo.ticks, &(&1.cents == 0))
      assert Enum.all?(geo.ticks, &(rem(&1.cents, 100) == 0))
    end

    test "every point lands inside the plot" do
      points = Performance.profit_curve(rows())
      geo = DashboardLive.profit_chart_geometry(points)

      for p <- String.split(geo.polyline, " ") do
        [x, y] = p |> String.split(",") |> Enum.map(&String.to_float/1)
        assert x >= geo.left and x <= geo.w - geo.right
        assert y >= geo.top and y <= geo.h - geo.bottom
      end
    end
  end

  test "money formatting: thousands separators and a real minus sign" do
    assert DashboardLive.format_signed_cents(364_675) == "+$3,646.75"
    assert DashboardLive.format_signed_cents(-9_608) == "−$96.08"
    assert DashboardLive.format_signed_cents(0) == "$0.00"
    assert DashboardLive.format_pct(-0.026346) == "−2.6%"
    assert DashboardLive.format_pct(0.2950, false) == "29.5%"
  end
end
