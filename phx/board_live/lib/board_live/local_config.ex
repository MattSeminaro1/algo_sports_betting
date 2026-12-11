defmodule BoardLive.LocalConfig do
  @moduledoc """
  Reads config.local.json -- the same gitignored file shared/config.py reads.

  WHY THE FILE AND NOT AN ENV VAR. Every other secret this app needs
  (PARLAY_API_KEY, SECRET_KEY_BASE, DEADMAN_URL) is passed to the Windows
  service explicitly, because a service does not inherit a user profile. That
  is right for those: they are needed at boot, and a missing one is a startup
  failure worth seeing immediately.

  The ntfy topic is different. It is read on demand, it is already in
  config.local.json because Python's own notify.py reads it there, and copying
  it into the service definition would create a second place to update -- so
  rotating the topic would silently leave Elixir pushing to the old one until
  someone remembered to reinstall the service. One file, one truth.

  Cached for @ttl_ms so a button press does not stat and parse the file every
  time, but not cached forever, so editing config.local.json takes effect
  without restarting the service.
  """
  use GenServer

  @ttl_ms 60_000

  def start_link(_opts), do: GenServer.start_link(__MODULE__, %{}, name: __MODULE__)

  @doc "A value from config.local.json, or nil. Never raises, never blocks long."
  def get(key) when is_binary(key) do
    GenServer.call(__MODULE__, {:get, key}, 5_000)
  catch
    # The config file must never be the reason a page fails to render.
    :exit, _ -> nil
  end

  @impl true
  def init(state), do: {:ok, Map.put(state, :loaded_at, 0)}

  @impl true
  def handle_call({:get, key}, _from, state) do
    state = refresh(state)
    {:reply, Map.get(state[:values] || %{}, key), state}
  end

  defp refresh(state) do
    now = System.monotonic_time(:millisecond)

    if now - (state[:loaded_at] || 0) < @ttl_ms and state[:values] do
      state
    else
      %{state | loaded_at: now} |> Map.put(:values, read())
    end
  end

  defp read do
    path = Path.join(Application.get_env(:board_live, :repo_root, "."), "config.local.json")

    with {:ok, body} <- File.read(path),
         {:ok, %{} = map} <- JSON.decode(body) do
      map
    else
      # A missing or malformed config is a feature being unconfigured, not an
      # error to shout about: the callers all degrade to "cannot push".
      _ -> %{}
    end
  rescue
    _ -> %{}
  end
end
