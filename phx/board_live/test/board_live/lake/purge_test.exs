defmodule BoardLive.Lake.PurgeTest do
  @moduledoc """
  candidates/2 and purge!/2 against a scratch directory tree -- this is
  real, permanent deletion, so it never runs against anything but a
  throwaway tmp dir.
  """
  use ExUnit.Case, async: true

  alias BoardLive.Lake.Purge

  setup do
    tmp =
      Path.join(System.tmp_dir!(), "board_live_purge_test_#{System.unique_integer([:positive])}")

    on_exit(fn -> File.rm_rf!(tmp) end)
    %{tmp: tmp}
  end

  test "no data/events directory: no candidates, no error", %{tmp: tmp} do
    assert Purge.candidates(tmp, 30) == []
  end

  test "only partitions strictly older than the cutoff are candidates", %{tmp: tmp} do
    old = Date.utc_today() |> Date.add(-40) |> Date.to_iso8601()
    recent = Date.utc_today() |> Date.add(-5) |> Date.to_iso8601()
    write(tmp, old)
    write(tmp, recent)

    assert [dir] = Purge.candidates(tmp, 30)
    assert String.ends_with?(dir, "date=#{old}")
  end

  test "purge! deletes only the eligible directories and reports bytes freed", %{tmp: tmp} do
    old = Date.utc_today() |> Date.add(-40) |> Date.to_iso8601()
    recent = Date.utc_today() |> Date.add(-5) |> Date.to_iso8601()
    old_dir = write(tmp, old, content: "0123456789")
    recent_dir = write(tmp, recent, content: "x")

    result = Purge.purge!(tmp, 30)

    assert result.deleted_dirs == 1
    assert result.freed_bytes == 10
    refute File.exists?(old_dir)
    assert File.exists?(recent_dir)
  end

  test "purge! with nothing eligible deletes nothing", %{tmp: tmp} do
    recent = Date.utc_today() |> Date.to_iso8601()
    write(tmp, recent)

    result = Purge.purge!(tmp, 30)
    assert result == %{deleted_dirs: 0, freed_bytes: 0, dirs: []}
  end

  defp write(tmp, date, opts \\ []) do
    content = Keyword.get(opts, :content, "x")
    dir = Path.join([tmp, "data/events", "date=#{date}", "venue=board_live"])
    File.mkdir_p!(dir)
    File.write!(Path.join(dir, "matched.jsonl"), content)
    Path.join([tmp, "data/events", "date=#{date}"])
  end
end
