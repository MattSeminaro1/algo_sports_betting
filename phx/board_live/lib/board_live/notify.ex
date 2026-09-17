defmodule BoardLive.Notify do
  @moduledoc """
  Sends an ntfy notification -- the Elixir counterpart to shared/notify.py's
  push/1, using the same topic from the same config.local.json.

  Deliberately much smaller than the Python one: no signed action buttons, no
  command topic. Those exist so a notification can ASK THE DAEMON TO DO
  something (re-run the scan, grade settlement), and they carry an HMAC because
  ntfy has no access control. Nothing here asks for an action -- it reports a
  shortlist a human then acts on themselves -- so there is nothing to sign and
  no reason to reach the command topic at all.
  """
  require Logger

  @host "https://ntfy.sh"
  @timeout_ms 10_000

  @doc "Where alerts go, or nil when nothing is configured."
  def topic, do: BoardLive.LocalConfig.get("ntfy_topic")

  @doc """
  `:ok`, `{:error, :not_configured}` or `{:error, reason}`.

  Never raises: a failed notification must not take down whatever was trying
  to send it.
  """
  def push(title, body, opts \\ []) do
    cond do
      # REAL PUSHES ARE OFF IN TEST, for the same reason BoardLive.Health's
      # dead-man ping is: config/test.exs points :repo_root at the real repo, so
      # LocalConfig reads the REAL config.local.json and returns the REAL ntfy
      # topic. Without this, a test that clicks the button sends an actual
      # notification to an actual phone -- and the test still passes, so nobody
      # would learn it from a red suite. Defaults to enabled, so a new
      # environment pushes for real rather than silently swallowing.
      not Application.get_env(:board_live, :push_notifications, true) ->
        {:error, :disabled}

      true ->
        # Read ONCE. This called topic() in the guard and again in the body,
        # which is two GenServer round trips for one value -- and, worse, two
        # reads that could disagree if the config were rewritten between them.
        case topic() do
          nil -> {:error, :not_configured}
          t -> post(t, title, body, opts)
        end
    end
  end

  defp post(topic, title, body, opts) do
    # HEADERS MUST BE LATIN-1, and this is not theoretical -- shared/notify.py
    # carries the same note because a single "→" in a title raised
    # UnicodeEncodeError inside the POST, the push was swallowed, and the
    # notification simply never arrived. Player names routinely carry
    # diacritics, so a title built from one WILL hit this. The body is UTF-8 and
    # fine; only the header needs flattening.
    headers = [
      {~c"Title", to_latin1(title)},
      {~c"Priority", String.to_charlist(Keyword.get(opts, :priority, "default"))},
      {~c"Tags", String.to_charlist(Keyword.get(opts, :tags, "moneybag"))}
    ]

    request =
      {String.to_charlist("#{@host}/#{topic}"), headers, ~c"text/plain",
       :unicode.characters_to_binary(body)}

    case :httpc.request(:post, request, [{:timeout, @timeout_ms}], []) do
      {:ok, {{_, status, _}, _, _}} when status in 200..299 ->
        :ok

      {:ok, {{_, status, _}, _, _}} ->
        Logger.warning("BoardLive.Notify: ntfy returned #{status}")
        {:error, {:http, status}}

      {:error, reason} ->
        Logger.warning("BoardLive.Notify: push failed (#{inspect(reason)})")
        {:error, reason}
    end
  rescue
    e ->
      Logger.warning("BoardLive.Notify: push raised (#{Exception.message(e)})")
      {:error, :exception}
  end

  # Strips anything a latin-1 header cannot carry rather than failing the send:
  # a title reading "Jose Ramirez" is worth infinitely more than no push at all.
  defp to_latin1(s) do
    s
    |> String.normalize(:nfd)
    |> String.replace(~r/[^\x00-\x7F]/u, "")
    |> String.to_charlist()
  end
end
