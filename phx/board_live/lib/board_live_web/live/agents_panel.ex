defmodule BoardLiveWeb.AgentsPanel do
  @moduledoc """
  The Agents tab: what the team is doing, and a box to tell one to do something.

  A SEPARATE MODULE for the same reason DocsPanel is one -- dashboard_live.ex
  is already 2,000+ lines and every tab added to it buries the LiveView logic
  a little further. The events are still handled in DashboardLive, because
  that is where the socket lives; only the markup is here.

  WHY THE ASK BOX IS SAFE ON A WEB PAGE. It sends free text to a model, which
  normally deserves suspicion. It is fine here because `ask` is routed through
  the SEALED profile for every agent -- three read-only SQL tools, no shell, no
  filesystem -- so the worst a crafted question can produce is a SELECT. That
  was a deliberate decision in agents/runner.py made before this UI existed,
  and this page is the payoff.

  RUN IS NOT THE SAME and the page says so rather than hiding it. Four agents
  can rewrite the repository and push to main; their buttons are marked, and
  the fence and test gate in agents/fence.py are what make the outcome safe,
  not the button.
  """
  use BoardLiveWeb, :html

  attr :agents, :list, required: true
  attr :answers, :map, default: %{}
  attr :busy, :any, default: nil
  attr :open_report, :string, default: nil
  attr :report_body, :string, default: nil

  def panel(assigns) do
    ~H"""
    <div>
      <p class="text-xs text-gray-500 mb-3">
        Six agents share one runner. <strong>Ask</strong> is always read-only --
        every question goes through the sealed profile (three SQL tools, no
        shell, no filesystem) whichever agent you point it at, so asking the SRE
        why a job failed can never make it patch something.
        <strong>Run</strong> is the verb that lets an agent act: the four marked
        <span class="text-amber-700 font-medium">writes</span> can change code
        and commit to main. Every such patch is scope-checked against
        <code>agents/fence.py</code> and must leave the full test suite green,
        or it is reverted and parked on a branch.
      </p>

      <div :for={a <- @agents} class="border rounded p-3 mb-3">
        <div class="flex items-center justify-between mb-1">
          <div class="flex items-center gap-2">
            <span class="font-medium text-sm">{a.name}</span>
            <span class={[
              "text-[10px] px-1.5 py-0.5 rounded border",
              if(a.name in ~w(sre writer streaming),
                do: "border-amber-400 text-amber-700 bg-amber-50",
                else: "border-gray-300 text-gray-500"
              )
            ]}>
              {if a.name in ~w(sre writer streaming), do: "writes", else: "read-only"}
            </span>
            <span class={["text-[10px] px-1.5 py-0.5 rounded", state_class(a.state)]}>
              {state_label(a)}
            </span>
          </div>
          <div class="flex items-center gap-2">
            <button
              phx-click="agent_run"
              phx-value-name={a.name}
              disabled={@busy != nil}
              class="px-2 py-0.5 rounded border border-gray-300 text-xs text-gray-700 disabled:opacity-40"
            >
              {if @busy == a.name, do: "running…", else: "run"}
            </button>
            <button
              :if={a.report}
              phx-click="agent_report"
              phx-value-name={a.name}
              class="px-2 py-0.5 rounded border border-gray-300 text-xs text-gray-600"
            >
              {if @open_report == a.name, do: "hide report", else: "last report"}
            </button>
          </div>
        </div>

        <p class="text-xs text-gray-500">
          {role(a.name)}
          <span :if={a.cost} class="text-gray-400">
            · last run ${:erlang.float_to_binary(a.cost * 1.0, decimals: 2)} notional
          </span>
          <span :if={a.seconds} class="text-gray-400">
            · {trunc(a.seconds)}s
          </span>
        </p>

        <p :if={a.error not in [nil, ""]} class="text-xs text-red-700 mt-1">
          {a.error}
        </p>

        <form id={"ask-#{a.name}"} phx-submit="agent_ask" class="flex items-center gap-2 mt-2">
          <input type="hidden" name="name" value={a.name} />
          <input
            type="text"
            name="question"
            placeholder={"ask #{a.name} something (read-only)"}
            class="flex-1 border rounded px-2 py-1 text-xs"
            autocomplete="off"
          />
          <button
            type="submit"
            disabled={@busy != nil}
            class="px-2 py-0.5 rounded border border-gray-300 text-xs disabled:opacity-40"
          >
            ask
          </button>
        </form>

        <pre
          :if={@answers[a.name]}
          class="mt-2 p-2 bg-gray-50 border rounded text-[11px] whitespace-pre-wrap overflow-x-auto"
        >{@answers[a.name]}</pre>

        <pre
          :if={@open_report == a.name and @report_body}
          class="mt-2 p-2 bg-gray-50 border rounded text-[11px] whitespace-pre-wrap overflow-x-auto max-h-96 overflow-y-auto"
        >{@report_body}</pre>
      </div>

      <p class="text-xs text-gray-500 mt-3">
        Full traces -- every prompt, answer, token count and cost, including the
        runs that failed -- are in Langfuse. This page shows the run log; that
        one shows the reasoning.
      </p>
    </div>
    """
  end

  # An unfinished run older than an hour is a corpse, not a live one: the same
  # row shape means "in flight" and "killed mid-flight", and showing a spinner
  # for a run that died on Tuesday is the state you would wrongly act on.
  defp state_label(%{state: :never}), do: "never run"
  defp state_label(%{state: :running}), do: "RUNNING"
  defp state_label(%{state: :orphaned}), do: "never finished"
  defp state_label(%{state: :failed, age_h: h}), do: "FAILED #{fmt_age(h)}"
  # Named, not red: the run refused on purpose. Amber for the same reason
  # :orphaned is -- something a human should look at, nothing that broke.
  defp state_label(%{state: :declined, age_h: h}), do: "DECLINED #{fmt_age(h)}"
  defp state_label(%{age_h: h}), do: fmt_age(h)

  defp fmt_age(nil), do: "-"
  defp fmt_age(h) when h < 1, do: "just now"
  defp fmt_age(h) when h < 48, do: "#{trunc(h)}h ago"
  defp fmt_age(h), do: "#{Float.round(h / 24, 1)}d ago"

  defp state_class(:running), do: "bg-blue-100 text-blue-800"
  defp state_class(:failed), do: "bg-red-100 text-red-800"
  defp state_class(:orphaned), do: "bg-amber-100 text-amber-800"
  defp state_class(:declined), do: "bg-amber-100 text-amber-800"
  defp state_class(:never), do: "bg-gray-100 text-gray-600"
  defp state_class(_), do: "bg-green-100 text-green-800"

  defp role("analyst"), do: "Reads the archive and says what is wrong or surprising."
  defp role("pm"), do: "Ranks what the team should do next. Cannot dispatch anyone."
  defp role("sre"), do: "Fixes failing and absent jobs."
  defp role("writer"), do: "Keeps documentation honest -- prose and docstrings only."
  defp role("streaming"), do: "Gets every board row matched to something that can price it."
  defp role(_), do: ""
end
