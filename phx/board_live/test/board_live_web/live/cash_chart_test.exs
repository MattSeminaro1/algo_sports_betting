defmodule BoardLiveWeb.CashChartTest do
  @moduledoc "The Performance tab's net-over-time chart scaling and money formatting."
  use ExUnit.Case, async: true

  alias BoardLiveWeb.DashboardLive

  defp point(i, cum), do: %{i: i, created_at: "2026-09-0#{i}T12:00:00-05:00", cum_cents: cum}

  test "the zero line is always a gridline, even when every point is positive" do
    geo = DashboardLive.cash_chart_geometry([point(1, 5_000)])
    assert Enum.any?(geo.ticks, &(&1.cents == 0))
    assert Enum.all?(geo.ticks, &(rem(&1.cents, 100) == 0))
  end

  test "every point lands inside the plot" do
    geo = DashboardLive.cash_chart_geometry([point(1, -10_000), point(2, -6_000), point(3, 500)])

    for p <- String.split(geo.polyline, " ") do
      [x, y] = p |> String.split(",") |> Enum.map(&String.to_float/1)
      assert x >= geo.left and x <= geo.w - geo.right
      assert y >= geo.top and y <= geo.h - geo.bottom
    end
  end

  test "money formatting: thousands separators and a real minus sign" do
    assert DashboardLive.format_signed_cents(373_692) == "+$3,736.92"
    assert DashboardLive.format_signed_cents(-45_000) == "−$450.00"
    assert DashboardLive.format_signed_cents(0) == "$0.00"
  end
end
