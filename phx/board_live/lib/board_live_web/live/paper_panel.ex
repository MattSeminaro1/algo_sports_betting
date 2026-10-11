defmodule BoardLiveWeb.PaperPanel do
  @moduledoc """
  The Paper tab: would the recommendations have made money.

  A SEPARATE MODULE like DocsPanel and AgentsPanel -- dashboard_live.ex is past
  2,000 lines and every tab added inline buries the LiveView logic further. Only
  the markup lives here.

  WHAT THIS TAB IS FOR, stated because it is easy to confuse with the Performance
  tab next to it: Performance shows the REAL ledger, money actually deposited and
  withdrawn. This shows a FICTIONAL one -- one flat unit per recommended entry,
  recorded before the games and settled after. Neither is a substitute for the
  other, and the design keeps them apart: no dollar signs here, only units.

  THE COLUMN THAT MATTERS AS MUCH AS THE ROI is `grade%`. It used to read 0% for
  promo because settlement matched the exact LINE, so a flash sale -- by
  definition a line no book offers -- had nothing to match. That was fixed on
  2026-09-30 by grading against the player's ACTUAL VALUE instead, which does not
  depend on the line, and this moduledoc said "can never settle" until then.

  What remains behind a low grade% is ORDINARY COVERAGE: a player with no outcome
  recorded for that date, an esports leg with no outcome feed at all, or a season
  -long total (NHLSZN quotes points at 57.5-128.5) that no single game can settle.
  Those are per-league gaps that close as coverage improves, not a structural
  impossibility. A table showing only settled entries would still imply the rest
  were fine, so every section is listed.
  """
  use BoardLiveWeb, :html

  attr :summary, :map, required: true
  attr :sources, :list, default: []
  attr :triggers, :list, default: []
  attr :sections, :list, required: true
  attr :entries, :list, required: true
  attr :curve, :list, default: []
  attr :open_entry, :integer, default: nil

  def panel(assigns) do
    ~H"""
    <div>
      <p class="text-xs text-gray-500 mb-3">
        Every entry the report recommended, recorded <strong>before</strong> the
        games and settled afterwards — so nothing here is tuned on its own result.
        One flat unit per entry: this is a return per recommendation, not a
        bankroll. The real ledger is the Performance tab; these are units, not
        dollars.
      </p>

      <div :if={@summary.settled == 0} class="border rounded p-3 mb-4 bg-amber-50">
        <div class="text-sm font-medium text-amber-900">Nothing settled yet</div>
        <p class="text-xs text-amber-800 mt-1">
          {@summary.recorded} entry(ies) recorded, {@summary.pending} awaiting
          grading, {@summary.ungradeable} with no outcome in the archive yet and
          {@summary.unresolvable} that can never be dated. A return needs settled
          entries; give it a week or two of slates.
        </p>
      </div>

      <div :if={@summary.settled > 0} class="border rounded p-3 mb-4">
        <div class="flex items-baseline justify-between">
          <div class="text-sm font-medium">Paper record</div>
          <div class={[
            "text-2xl font-semibold tabular-nums",
            cond do
              @summary.roi == nil -> "text-gray-500"
              @summary.roi > 0 -> "text-green-700"
              true -> "text-red-700"
            end
          ]}>
            {pct(@summary.roi)}
          </div>
        </div>
        <p class="text-xs text-gray-500 mt-1">
          {@summary.settled} settled ·
          <span class="text-green-700">{@summary.won}W</span>
          <span class="text-red-700">{@summary.lost}L</span>
          <span class="text-gray-500">{@summary.void}V</span>
          · staked {units(@summary.staked)}, returned {units(@summary.returned)}
        </p>
        <%!-- WHY THE LAST DAY OR TWO IS MISSING FROM THE FIGURE. An entry is
              lost on its first leg known to have missed and won only once every
              leg has an outcome, so a slate still being graded contributes its
              losses before its wins. Measured 2026-10-11: win rate 6.9% on
              slates 0-1 days old against 16.1% at 8+ days, monotonic through
              the middle. Leaving them in does not add noise, it subtracts
              return. Stated on the page because a reader comparing this with
              `python -m run.paper` would otherwise find two different ROIs and
              no explanation; both exclude the same window. --%>
        <p class="text-xs text-gray-400 mt-1">
          Slates newer than {BoardLive.Paper.maturity_d()} days are excluded: a
          part-graded slate reports its losses first, so a fresh ROI reads worse
          than it is.
        </p>
        <%!-- THE SAMPLE SIZE, IN THE SAME BREATH AS THE NUMBER. Two coin flips
              produced +50% on 2026-09-30; a reader who sees the percentage
              without the count has been told something false. --%>
        <p :if={@summary.settled < 30} class="text-xs text-amber-700 mt-1">
          <strong>Too few to mean anything.</strong> {@summary.settled} settled
          entries; roughly 30 before a return is separable from noise. At this
          sample a coin that came up heads twice reads as +50%.
        </p>
      </div>

      <%!-- WHAT THE RECORD CANNOT SEE, above the returns rather than below them.
            The sections with 0% gradeable carry the biggest claimed EVs, so
            burying this under a table of measured sections would be the exact
            misleading emphasis the moduledoc warns about. --%>
      <div :if={blind = Enum.filter(@sections, &(&1.gradeable_pct == 0.0))}>
        <div :if={blind != []} class="border border-amber-300 rounded p-3 mb-4 bg-amber-50">
          <div class="text-sm font-medium text-amber-900">
            Not measurable at all
          </div>
          <p class="text-xs text-amber-800 mt-1">
            <span :for={d <- blind} class="mr-3 font-mono">
              {d.section} ({d.recorded})
            </span>
          </p>
          <p class="text-xs text-amber-800 mt-1">
            Nothing in the archive records an outcome for at least one leg of
            every entry in these sections. A <strong>flash line</strong> is no
            longer a reason — settlement compares the player's actual value, so a
            0.5 promo line grades fine. What is left is ordinary coverage: a
            player with no outcome for that date, an esports leg with no outcome
            feed at all, or a season-long total no single game can settle. So the
            ROI above describes the part that can be checked, and these are the
            parts that cannot be — yet.
          </p>
        </div>
      </div>

      <%!-- THE PUSH AGAINST THE SIMULATED BETTOR. Shown before the other
            splits because it is the one distinction a reader must not miss:
            push is what a human was sent, auto is a bot acting on every +EV
            call, and summing them would report the maximum of many draws as
            one recommendation. --%>
      <div :if={@triggers != []} class="border rounded p-3 mb-4">
        <div class="text-sm font-medium mb-1">Push vs simulated bettor</div>
        <table class="w-full text-xs">
          <thead class="text-gray-500 border-b">
            <tr>
              <th class="text-left py-1 pr-3">trigger</th>
              <th class="text-right py-1 pr-3">recorded</th>
              <th class="text-right py-1 pr-3">settled</th>
              <th class="text-right py-1 pr-3">W</th>
              <th class="text-right py-1 pr-3">L</th>
              <th class="text-right py-1">ROI</th>
            </tr>
          </thead>
          <tbody>
            <tr :for={d <- @triggers} class="border-b last:border-0">
              <td class="py-1 pr-3 font-mono">{d.trigger}</td>
              <td class="py-1 pr-3 text-right tabular-nums">{d.recorded}</td>
              <td class="py-1 pr-3 text-right tabular-nums">{d.settled}</td>
              <td class="py-1 pr-3 text-right tabular-nums text-green-700">{d.won}</td>
              <td class="py-1 pr-3 text-right tabular-nums text-red-700">{d.lost}</td>
              <td class={[
                "py-1 text-right tabular-nums font-medium",
                cond do
                  d.roi == nil -> "text-gray-400"
                  d.roi > 0 -> "text-green-700"
                  true -> "text-red-700"
                end
              ]}>
                {pct(d.roi)}
              </td>
            </tr>
          </tbody>
        </table>
        <p class="text-xs text-gray-500 mt-2">
          <strong>push</strong> is what you were actually sent, including entries
          shown under breakeven. <strong>auto</strong> is a bot placing every +EV
          call the board offered during the day &mdash; more data, sooner, and a
          narrower question. They are never summed: sampling one board repeatedly
          and keeping the best is how <code>max_by(line_edge)</code> once
          maximised reported edge by selecting the worst data. Re-sampling an
          unchanged recommendation records nothing, so the count grows only when
          the recommendation does.
        </p>
      </div>

      <%!-- BATCH vs ELIXIR, above the section split. It is the comparison the
            other two tools cannot make: push_comparisons says they disagreed and
            never who was right, and run/shadow.py answers in legs, which does
            not convert to a return. --%>
      <h3 class="text-sm font-medium mb-2">By recommender</h3>
      <div class="overflow-x-auto mb-4">
        <table class="w-full text-xs">
          <thead class="text-gray-500 border-b">
            <tr>
              <th class="text-left py-1 pr-3">recommender</th>
              <th class="text-right py-1 pr-3">recorded</th>
              <th class="text-right py-1 pr-3">settled</th>
              <th class="text-right py-1 pr-3">grade%</th>
              <th class="text-right py-1 pr-3">W</th>
              <th class="text-right py-1 pr-3">L</th>
              <th class="text-right py-1">ROI</th>
            </tr>
          </thead>
          <tbody>
            <tr :for={d <- @sources} class="border-b last:border-0">
              <td class="py-1 pr-3 font-mono">{d.source}</td>
              <td class="py-1 pr-3 text-right tabular-nums">{d.recorded}</td>
              <td class="py-1 pr-3 text-right tabular-nums">{d.settled}</td>
              <td class={[
                "py-1 pr-3 text-right tabular-nums",
                if(d.gradeable_pct == 0.0, do: "text-amber-700 font-medium")
              ]}>
                {round(d.gradeable_pct)}%
              </td>
              <td class="py-1 pr-3 text-right tabular-nums text-green-700">{d.won}</td>
              <td class="py-1 pr-3 text-right tabular-nums text-red-700">{d.lost}</td>
              <td class={[
                "py-1 text-right tabular-nums font-medium",
                cond do
                  d.roi == nil -> "text-gray-400"
                  d.roi > 0 -> "text-green-700"
                  true -> "text-red-700"
                end
              ]}>
                {pct(d.roi)}
              </td>
            </tr>
            <tr :if={@sources == []}>
              <td colspan="7" class="py-2 text-gray-500">nothing recorded yet</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="text-xs text-gray-500 mb-4">
        They are not two rankings of one board: Elixir prices off live book quotes
        for the sports it streams, batch off a once-daily match across every
        league — so they routinely recommend different leagues entirely. They also
        quote different multipliers for the same size (6.0x against 5.5x), and
        each entry is scored against the breakeven it was actually shown.
      </p>

      <h3 class="text-sm font-medium mb-2">By section</h3>
      <div class="overflow-x-auto mb-4">
        <table class="w-full text-xs">
          <thead class="text-gray-500 border-b">
            <tr>
              <th class="text-left py-1 pr-3">section</th>
              <th class="text-right py-1 pr-3">recorded</th>
              <th class="text-right py-1 pr-3">settled</th>
              <th class="text-right py-1 pr-3">grade%</th>
              <th class="text-right py-1 pr-3">W</th>
              <th class="text-right py-1 pr-3">L</th>
              <th class="text-right py-1">ROI</th>
            </tr>
          </thead>
          <tbody>
            <tr :for={d <- @sections} class="border-b last:border-0">
              <td class="py-1 pr-3 font-mono">{d.section}</td>
              <td class="py-1 pr-3 text-right tabular-nums">{d.recorded}</td>
              <td class="py-1 pr-3 text-right tabular-nums">{d.settled}</td>
              <td class={[
                "py-1 pr-3 text-right tabular-nums",
                if(d.gradeable_pct == 0.0, do: "text-amber-700 font-medium")
              ]}>
                {round(d.gradeable_pct)}%
              </td>
              <td class="py-1 pr-3 text-right tabular-nums text-green-700">{d.won}</td>
              <td class="py-1 pr-3 text-right tabular-nums text-red-700">{d.lost}</td>
              <td class={[
                "py-1 text-right tabular-nums font-medium",
                cond do
                  d.roi == nil -> "text-gray-400"
                  d.roi > 0 -> "text-green-700"
                  true -> "text-red-700"
                end
              ]}>
                {pct(d.roi)}
              </td>
            </tr>
            <tr :if={@sections == []}>
              <td colspan="7" class="py-2 text-gray-500">
                nothing recorded yet — <code>python -m run.paper --record</code>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <h3 class="text-sm font-medium mb-2">Entries</h3>
      <div class="overflow-x-auto">
        <table class="w-full text-xs">
          <thead class="text-gray-500 border-b">
            <tr>
              <th class="text-left py-1 pr-3">slate</th>
              <th class="text-left py-1 pr-3">from</th>
              <th class="text-left py-1 pr-3">section</th>
              <th class="text-right py-1 pr-3">legs</th>
              <th class="text-right py-1 pr-3">needed</th>
              <th class="text-right py-1 pr-3">paid</th>
              <th class="text-left py-1 pr-3">result</th>
              <th class="text-left py-1"></th>
            </tr>
          </thead>
          <tbody>
            <%= for e <- @entries do %>
              <tr class="border-b last:border-0 align-top">
                <td class="py-1 pr-3 font-mono whitespace-nowrap">{e.slate_date}</td>
                <%!-- WHICH RECOMMENDER, and whether a human was sent it. Without
                      these the entries table is a list of bets with no way to
                      tell whose they were -- and batch and elixir routinely
                      recommend different leagues entirely. --%>
                <td class="py-1 pr-3 whitespace-nowrap">
                  <span class="font-mono">{e.source}</span>
                  <span
                    :if={(e.trigger || "push") == "auto"}
                    class="ml-1 text-[10px] px-1 py-0.5 rounded bg-blue-100 text-blue-800"
                    title="placed by the simulated bettor during the day, not in a push"
                  >auto</span>
                </td>
                <td class="py-1 pr-3 font-mono">{e.section}</td>
                <td class="py-1 pr-3 text-right tabular-nums">{e.n_legs}</td>
                <td class="py-1 pr-3 text-right tabular-nums">
                  {fmt(e.breakeven)}x
                </td>
                <td class="py-1 pr-3 text-right tabular-nums">
                  {if e.payout, do: "#{fmt(e.payout)}x", else: "-"}
                </td>
                <td class="py-1 pr-3">
                  <span class={["px-1.5 py-0.5 rounded text-[10px]", chip(e.status)]}>
                    {label(e)}
                  </span>
                </td>
                <td class="py-1">
                  <button
                    phx-click="paper_legs"
                    phx-value-id={e.entry_id}
                    class="text-gray-500 underline decoration-dotted"
                  >
                    {if @open_entry == e.entry_id, do: "hide", else: "legs"}
                  </button>
                </td>
              </tr>
              <tr :if={@open_entry == e.entry_id}>
                <td colspan="8" class="pb-2 pl-2">
                  <div :for={l <- BoardLive.Paper.legs(e)} class="text-[11px] text-gray-600 font-mono">
                    {l["side"]} {l["player"]} {l["stat"]} {l["line"]}
                  </div>
                </td>
              </tr>
            <% end %>
            <tr :if={@entries == []}>
              <td colspan="8" class="py-2 text-gray-500">no entries recorded</td>
            </tr>
          </tbody>
        </table>
      </div>

      <p class="text-xs text-gray-500 mt-3">
        <strong>A leg rate is not this number.</strong> The Performance tab shows
        goblin legs landing about 66% of the time; a 3-pick containing one pays
        3.5x, which loses. Those are different questions and this tab answers the
        second. Sections measured as clearly losing over enough entries are
        dropped from the report automatically —
        <code>python -m run.paper --suppressed</code> says which. Nothing here can
        turn a section back on; that is deliberate.
      </p>
    </div>
    """
  end

  defp pct(nil), do: "-"
  defp pct(x), do: "#{if x > 0, do: "+"}#{:erlang.float_to_binary(x * 100.0, decimals: 1)}%"

  defp units(x), do: "#{:erlang.float_to_binary(x * 1.0, decimals: 1)}u"

  defp fmt(nil), do: "-"
  defp fmt(x) when is_float(x), do: :erlang.float_to_binary(x, decimals: 2)
  defp fmt(x), do: to_string(x)

  # PENDING AND UNGRADEABLE READ DIFFERENTLY ON PURPOSE. "pending" has never
  # been graded; "no outcome" was graded and the archive held nothing for at
  # least one leg. BOTH ARE RETRIED on every settle pass, because settle_espn and
  # backfill widen coverage daily -- so "no outcome" means not yet, not never.
  #
  # "no date" (status `unresolvable`) IS THE ONE THAT MEANS NEVER, added
  # 2026-10-07. Its leg was recorded before game_date existed and the board row
  # that could supply one is pruned, so no future pass can change the answer and
  # it is no longer retried. Worded as the REASON rather than as "unresolvable"
  # because the reason is the actionable part: nothing is coming for this one,
  # and it is not a loss.
  #
  # This comment used to say an ungradeable entry "is re-examined when re-settled
  # by hand", which was false: paperstore.pending matched `status IS NULL` only,
  # so nothing revisited it by hand either. Nine auto entries placed before 04:00
  # on 2026-09-30 were settled at 11:05 that morning, before their games, and
  # would have stayed buried.
  defp label(%{status: nil}), do: "pending"
  defp label(%{status: "ungradeable", graded_legs: g, n_legs: n}),
    do: "no outcome (#{g || 0}/#{n})"

  defp label(%{status: "unresolvable", graded_legs: g, n_legs: n}),
    do: "no date (#{g || 0}/#{n})"

  defp label(%{status: "won", pushed: p}) when is_integer(p) and p > 0,
    do: "won (#{p} push)"

  defp label(%{status: s}), do: s

  defp chip(nil), do: "bg-gray-100 text-gray-600"
  defp chip("won"), do: "bg-green-100 text-green-800"
  defp chip("lost"), do: "bg-red-100 text-red-800"
  defp chip("void"), do: "bg-gray-100 text-gray-700"
  defp chip("ungradeable"), do: "bg-amber-100 text-amber-800"
  # Slate, not amber: amber reads as "waiting", and this one is not waiting.
  defp chip("unresolvable"), do: "bg-slate-100 text-slate-600"
  defp chip(_), do: "bg-gray-100 text-gray-600"
end
