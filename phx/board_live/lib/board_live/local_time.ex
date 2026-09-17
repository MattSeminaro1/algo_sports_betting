defmodule BoardLive.LocalTime do
  @moduledoc """
  Every timestamp the dashboard shows, in America/Chicago -- CST (UTC-6) in
  winter, CDT (UTC-5) from the second Sunday of March to the first Sunday of
  November -- formatted "2026-09-17 01:46".

  The inputs arrive in three different shapes and, before this, were shown in
  three different zones: board.db epochs rendered as UTC, PrizePicks'
  created_at strings shown in whatever offset PrizePicks recorded them in
  (-04:00, Eastern), and in-memory DateTimes as UTC. to_local/1 takes all
  three.

  WHY THE DST RULE IS WRITTEN OUT HERE instead of a time zone database: Elixir
  ships only Etc/UTC, and the usual answer (tzdata) auto-updates itself over
  the network from inside the running service, while `tz` is one more
  dependency to fetch and ship for one zone. The US rule has been unchanged
  since 2007 (Energy Policy Act of 2005). If Congress ever changes it, this is
  the one place to update -- and the tests pin both 2026 transitions.
  """

  @cst_offset -6 * 3600
  @cdt_offset -5 * 3600

  @doc """
  Converts a unix epoch (seconds, int or float), an ISO-8601 string with an
  offset, or a DateTime into a NaiveDateTime of Chicago wall-clock time.
  nil for nil or anything unparseable.
  """
  def to_local(nil), do: nil

  def to_local(epoch) when is_number(epoch) do
    epoch |> round() |> DateTime.from_unix!() |> to_local()
  end

  def to_local(%DateTime{} = dt) do
    utc = DateTime.shift_zone!(dt, "Etc/UTC")
    NaiveDateTime.add(DateTime.to_naive(utc), offset_seconds(utc), :second)
  end

  def to_local(s) when is_binary(s) do
    case DateTime.from_iso8601(s) do
      {:ok, dt, _offset} -> to_local(dt)
      _ -> nil
    end
  end

  def to_local(_), do: nil

  @doc "\"2026-09-17 01:46\" in Chicago time; \"-\" when there is nothing to show."
  def format(value, pattern \\ "%Y-%m-%d %H:%M") do
    case to_local(value) do
      nil -> "-"
      local -> Calendar.strftime(local, pattern)
    end
  end

  @doc "UTC offset in seconds for a UTC instant: -18000 (CDT) or -21600 (CST)."
  def offset_seconds(%DateTime{} = utc) do
    if dst?(utc), do: @cdt_offset, else: @cst_offset
  end

  @doc "\"CDT\" or \"CST\" for the instant given (any input to_local/1 accepts)."
  def abbreviation(value) do
    case value do
      %DateTime{} = dt -> if dst?(DateTime.shift_zone!(dt, "Etc/UTC")), do: "CDT", else: "CST"
      n when is_number(n) -> abbreviation(DateTime.from_unix!(round(n)))
      _ -> "CT"
    end
  end

  # DST starts at 02:00 CST on the second Sunday of March (08:00 UTC) and
  # ends at 02:00 CDT on the first Sunday of November (07:00 UTC).
  defp dst?(%DateTime{year: y} = utc) do
    start = DateTime.new!(nth_sunday(y, 3, 2), ~T[08:00:00], "Etc/UTC")
    stop = DateTime.new!(nth_sunday(y, 11, 1), ~T[07:00:00], "Etc/UTC")
    DateTime.compare(utc, start) != :lt and DateTime.compare(utc, stop) == :lt
  end

  defp nth_sunday(year, month, n) do
    first = Date.new!(year, month, 1)
    # Date.day_of_week/1: Monday = 1 ... Sunday = 7
    to_sunday = rem(7 - Date.day_of_week(first), 7)
    Date.add(first, to_sunday + 7 * (n - 1))
  end
end
