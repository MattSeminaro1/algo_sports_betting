defmodule BoardLive.LocalTimeTest do
  use ExUnit.Case, async: true

  alias BoardLive.LocalTime

  test "an epoch in September is CDT (UTC-5)" do
    # 2026-09-17 06:46:00 UTC
    assert LocalTime.format(1_789_627_560) == "2026-09-17 01:46"
    assert LocalTime.abbreviation(1_789_627_560) == "CDT"
  end

  test "a PrizePicks created_at recorded in Eastern is shown in Central" do
    assert LocalTime.format("2026-09-15T21:01:07.415-04:00") == "2026-09-15 20:01"
  end

  test "a DateTime in January is CST (UTC-6)" do
    assert LocalTime.format(~U[2026-01-15 18:30:00Z]) == "2026-01-15 12:30"
    assert LocalTime.abbreviation(~U[2026-01-15 18:30:00Z]) == "CST"
  end

  test "2026 spring-forward: Sunday March 8, 02:00 CST" do
    assert LocalTime.format(~U[2026-03-08 07:59:00Z]) == "2026-03-08 01:59"
    assert LocalTime.format(~U[2026-03-08 08:00:00Z]) == "2026-03-08 03:00"
  end

  test "2026 fall-back: Sunday November 1, 02:00 CDT" do
    assert LocalTime.format(~U[2026-11-01 06:59:00Z]) == "2026-11-01 01:59"
    assert LocalTime.format(~U[2026-11-01 07:00:00Z]) == "2026-11-01 01:00"
  end

  test "a UTC midnight crossing moves the date back" do
    assert LocalTime.format("2026-09-01T02:00:00Z") == "2026-08-31 21:00"
  end

  test "custom pattern, and nothing to show" do
    assert LocalTime.format(~U[2026-09-17 06:46:05Z], "%H:%M:%S") == "01:46:05"
    assert LocalTime.format(nil) == "-"
    assert LocalTime.format("not a date") == "-"
  end
end
