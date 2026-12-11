defmodule BoardLiveWeb.FormatBytesTest do
  @moduledoc "format_bytes/1 is pure -- tested directly, no LiveView."
  use ExUnit.Case, async: true
  alias BoardLiveWeb.DashboardLive

  test "picks the largest unit that keeps the number readable" do
    assert DashboardLive.format_bytes(0) == "0 B"
    assert DashboardLive.format_bytes(512) == "512 B"
    assert DashboardLive.format_bytes(1_500) == "1.5 KB"
    assert DashboardLive.format_bytes(2_500_000) == "2.5 MB"
    assert DashboardLive.format_bytes(3_500_000_000) == "3.5 GB"
  end
end
