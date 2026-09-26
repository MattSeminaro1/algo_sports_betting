# Project rules for Claude

## Keep documentation honest: update it in the SAME commit as the change it describes

This rule exists because it was broken three times in one session before the
user caught it by asking direct questions ("what feeds X", "why is Y still
Python", "has the diagram been updated") that the docs should already have
answered correctly. Each time, the prose got updated when a feature shipped
but something ADJACENT to it (a diagram, an older paragraph describing the
same thing from a different angle) didn't, and sat there contradicting the
newer, correct text until the user noticed.

**Whenever a change to this repo does any of the following, update every
place that describes it -- in the same commit, not a follow-up:**

- adds, removes, or changes what feeds a component (a new data source, a
  changed write target, a file one module reads that another now also reads)
- moves something's status (e.g. "not yet built" -> "built, not wired in" ->
  "live")
- changes which process/module writes to a file, table, or topic another
  module reads

**Before considering an architecture- or data-flow-affecting change done,
ask: "if the user asked me to explain this right now, using only what's
already written down, would the answer be correct?"** If no, fix it before
committing, not after being asked.

## phx/board_live specifically: the Docs tab has TWO representations that drift independently

`lib/board_live_web/live/docs_panel.ex` -- `BoardLiveWeb.DocsPanel.panel/1`,
split out of `dashboard_live.ex` on 2026-09-17, which now only renders
`<BoardLiveWeb.DocsPanel.panel :if={@tab == "docs"} />` -- has both prose
paragraphs AND a separate SVG architecture diagram (under "How it fits
together"). **Fixing the prose does not fix the diagram, and vice versa --
they are two separate pieces of text that happened to describe the same
thing.** Every stale-docs incident this session involved fixing one and
missing the other, or fixing both narrative English but leaving a stale
`<text>` label inside the `<svg>` block untouched.

Concrete checklist for any change touching `lib/board_live/**`:

1. Grep `docs_panel.ex` for every module, file path, and function name
   the change touches (e.g. `grep -n "BoardLive.Thing\|data/thing"`).
   `dashboard_live.ex` is NOT the Docs tab any more and grepping it alone
   finds nothing -- which is the failure mode this line exists to prevent.
2. Re-read each paragraph AND diagram label that grep turns up. Fix anything
   that no longer matches reality -- including a paragraph that was already
   "fixed" once before for a different reason and just happens to also
   mention the thing you're changing now.
3. Add a regression-guard assertion in `dashboard_live_test.exs` -- still the
   right file, it renders the live view with `?tab=docs` -- for new or
   changed Docs-tab text (prose and diagram both -- see the existing
   `assert html =~ "pickem_bridge.py"` / `assert html =~ "db preferred when
   populated"` style assertions), so future drift fails a test instead of
   waiting for the user to notice.
4. Run the full suite, restart the live server, verify HTTP 200, run the
   key-leak grep check -- the existing verification discipline this session
   established, unchanged.
