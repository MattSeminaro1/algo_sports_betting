defmodule BoardLiveWeb.DocsPanel do
  @moduledoc """
  The Docs tab: what this app is, how the pieces fit, and why each awkward
  decision was made that way.

  SPLIT OUT OF DashboardLive, which had grown to 3,305 lines with this
  accounting for 1,364 of them -- 41% of one file, and 14% of the entire
  Elixir codebase. It is static prose and one hand-written SVG: no assigns, no
  state, no events. Sitting next to mount/3 and the handle_event clauses it
  buried the actual LiveView logic, and every edit to the documentation
  rewrote the same file as every edit to the behaviour.

  IT IS STILL A FUNCTION COMPONENT, not a heex template file, for one specific
  reason: CLAUDE.md requires that the prose AND the SVG diagram in here be
  updated in the same commit as any change they describe, and
  dashboard_live_test.exs asserts on strings from both. Keeping it as ordinary
  Elixir keeps those assertions working exactly as before -- the move is a
  relocation, not a change in how it is tested.
  """
  use BoardLiveWeb, :html

  def panel(assigns) do
    ~H"""
    <div class="prose prose-sm max-w-none">
      <h2 class="text-lg font-semibold mt-0">What this is</h2>
      <p>
        Phase 1 of moving the streaming + in-memory matching + live board off
        Python asyncio and onto Phoenix/LiveView, per the agreed design: two
        websocket sources (ParlayAPI, the PrizePicks extension relay) feed an
        in-memory matcher, which pushes to this LiveView and archives to a
        data lake Python still does ML/backtesting against. This doc tab is
        the running status of that migration, not a finished feature list --
        update it as each phase below actually lands.
      </p>
      <p>
        <strong>What starts this app:</strong>
        the Windows service <code>board_live_board_live</code>, installed by
        <code>deploy/board_live_service.ps1</code>
        from a <code>MIX_ENV=prod</code>
        release. The wrapper is <strong>erlsrv</strong>, which ships inside
        erts -- Erlang's own answer to "run the BEAM as a Windows service" --
        so the VM is supervised by the Service Control Manager the way it would
        be by systemd on Linux: started at boot with nobody logged in, and
        restarted on failure by SCM policy rather than by a person. It is NOT
        in <code>install_tasks.ps1</code>; everything there drives a browser
        and genuinely needs a desktop session, while this needs a port and a
        disk. A new build ships through <code>run/deploy.py</code>, which
        the pulse runs automatically (see below).
      </p>
      <p>
        That is a fix, not a default. Until 2026-09-15 nothing started this app
        at all -- <code>docs/live_ui.md</code>
        said to run <code>mix phx.server</code>
        by hand -- so when the box rebooted at 09:31 that morning and nobody
        logged in until 19:14, the live feed was simply gone for ten hours on a
        machine that was powered on the entire time. Every check reported
        healthy throughout, because a process that never starts logs no
        failure. Ticks missed are missed for good: the book's quote on a game
        that has since started cannot be fetched back. The 18:30 watchdog now
        raises <code>live_feed_stalled</code>
        off <code>shared.eventlog</code>
        venue freshness, so the next one is loud.
      </p>
      <p>
        <strong>OTP was never the missing piece, which is worth being precise
        about.</strong>
        <code>BoardLive.Supervisor</code>
        is a real <code>:one_for_one</code>
        tree over Board, Matcher, ParlaySupervisor, Archive, the lake
        maintenance workers, Relay and the Endpoint. ParlaySocket dropping its
        connection or Archive crashing on a bad write is handled exactly as you
        would hope, invisibly. None of that failed on the 15th. What no runtime
        can do is supervise its own absence: once the OS has killed the VM
        there is no supervisor left to run, and supervision trees bottom out at
        "something outside must start this." That something is the service
        above -- the layer underneath Elixir, not inside it.
      </p>
      <p>
        Two consequences of being a service rather than a scheduled task, both
        deliberate. It does NOT inherit your user environment: a Windows
        service gets the system block, so <code>PARLAY_API_KEY</code>
        and <code>SECRET_KEY_BASE</code>
        are baked into the service definition at install time. Installed the
        obvious way instead, it would start cleanly, serve both ports, and
        never connect to ParlayAPI -- green everywhere, feed dead. And
        controlling it needs elevation, where a scheduled task did not; the
        trade is accepted because SCM restarts a crash on its own, so the
        manual path is only for a wedged VM.
      </p>
      <p>
        <strong>Four layers, because each one is blind to the next.</strong>
        <code>BoardLive.Supervisor</code>
        restarts a crashed child but cannot survive its own VM dying. The
        Windows service restarts a dead VM but cannot see one that is alive and
        producing nothing. The feed check below catches that, but runs on this
        machine and so dies with it. Only the last one survives the box itself.
      </p>
      <p>
        <strong>How "stalled" is decided, and why it stopped taking two
        hours.</strong>
        <code>BoardLive.Health.snapshot/0</code>
        is the single place that decides, and it has two callers: <code>/api/health</code>
        serves it (503 when every sport is silent) and the GenServer beside it
        reads it on a 60s timer. One function on purpose -- two copies of "what
        counts as healthy" drift, and then the dashboard and the alert disagree
        about whether anything is wrong.
      </p>
      <p>
        The reason that is worth a new endpoint: the old check read the
        ARCHIVE's file mtime, and matched rows are slate-driven -- a thin
        Tuesday legitimately produces none for hours, so it had to allow a
        two-hour grace before daring to call anything wrong. Frames are
        heartbeat-driven. The upstream sends one every 30 seconds whether or
        not a game exists, which is why <code>@silence_timeout_ms</code>
        is 75 seconds. Judging on frames instead of rows turns a two-hour maybe
        into a sub-minute certainty, and the archive check stays as the slower,
        independent second opinion.
      </p>
      <p>
        <strong>The app reports; it never decides.</strong>
        Nothing in here pushes an alert, because a process cannot report its
        own absence -- if this app is down so is <code>/api/health</code>, and the ABSENCE of a reply is the signal.
        <code>run/pulse.py</code>
        looks for exactly that absence every five minutes, because noticing it
        is the one thing this app structurally cannot do for itself. Since
        2026-10-15 it also watches the board poller this app now reads
        (<code>poller_stale</code> after 45 minutes without a finished
        <code>run/poll_board.py</code>), since the daily board check waits a
        full 26 hours, and the daily watchdog itself
        (<code>watchdog_missed</code> after 30 hours) -- a once-a-day job
        cannot report its own missed day, and after the 2026-10-14 reboot
        every daily task skipped without a word.
        <strong>An outage upstream is one alert, not four:</strong> since
        2026-10-20, three polls in a row failing on ParlayAPI's side raise
        <code>parlayapi_down</code>, which absorbs <code>live_feed_stalled</code>
        and <code>poller_stale</code> while it lasts and sends no SRE agent --
        on 2026-10-18 a nine-hour ParlayAPI outage paged the stalled feed every
        30 minutes and dispatched the SRE three nights running. This app going
        quiet while the polls succeed is still a local fault and still pages.
        <strong>This app can also be live and wrong:</strong> it runs a
        release build, not the code, so since 2026-10-15 the daily watchdog
        raises <code>deploy_stale</code> when a commit to
        <code>phx/board_live</code> has waited over 6 hours undeployed. It
        found this service on the 10-07 build, 13 commits behind -- something
        the streaming agent had written that morning in a report nothing
        pushed. <strong>Agents deploy it now:</strong>
        <code>python -m run.deploy</code> starts the elevated task
        <code>algo - deploy board_live</code> (registered once by
        <code>deploy/register_deploy_task.ps1</code>), but only for committed
        code whose <code>mix test</code> and prod compile pass while the old
        build still serves, then checks <code>/api/health</code> and pushes
        the result. <code>run/pulse.py</code> starts it once a commit has
        been quiet 30 minutes and does not page the ~4-minute restart as an
        outage; <code>deploy_stale</code> therefore means auto-deploy is
        stuck, and dispatches the SRE agent.
      </p>
      <p>
        <strong>The dead man's switch is pinged from HERE, not from Python,
        and that placement is the whole point.</strong>
        <code>BoardLive.Health</code>
        pings <code>DEADMAN_URL</code>
        every 60 seconds while healthy and hits <code>/fail</code>
        when it knows it is not, so an external service alerts the moment the
        pings stop. Put that pinger in a Python script instead and it would
        cheerfully keep reporting "alive" while this app was dead -- monitoring
        that lies in the reassuring direction. Because the arbiter is off-box,
        it is also the only signal here that survives the machine losing power,
        which is the one failure every other check on this list shares fate
        with. Unset by default, and <code>/api/health</code>
        reports <code>deadman_configured</code>
        so an unarmed switch cannot be mistaken for a quiet one.
      </p>
      <p>
        <strong>BoardLive.VmMonitor</strong>
        covers the failure none of the above sees: not a crash, but slow
        degradation. It registers <code>:erlang.system_monitor</code>
        for long GC pauses, oversized heaps and busy ports, and only LOGS them.
        Deliberately not alerts -- a long GC while indexing the board is normal,
        and paging on normal behaviour is how a signal gets muted. Its value is
        being in <code>data/logs/board_live.log</code>
        next to whatever went wrong an hour later.
      </p>

      <h2 class="text-lg font-semibold">How it fits together</h2>
      <p class="text-xs text-gray-500">
        Solid arrows are live and running. Dashed arrows are either
        read-only history (BoardLive.History reading the archive back) or
        not built (Python ML/backtesting against the data lake, as
        originally planned -- see research/ at the repo root).
      </p>
      <svg
        viewBox="0 0 820 700"
        class="w-full h-auto"
        role="img"
        aria-label="Pipeline diagram: ParlayAPI and PrizePicks feed BoardLive.Matcher via board:ticks, which emits board:matched to the LiveView UI and BoardLive.Archive. The PrizePicks browser extension feeds BoardLive.Relay (live, real traffic, cut over 2026-09-14), which writes board.db and the account tables, minus identity resolution and a few entries columns; pickem_bridge.py is retired. The Performance tab also reads board.db's account tables, polled once a second by BoardLive.Performance.Watcher so writes from the daily Python reconciliation stream in too."
      >
        <defs>
          <marker
            id="arrow"
            viewBox="0 0 10 10"
            refX="9"
            refY="5"
            markerWidth="7"
            markerHeight="7"
            orient="auto-start-reverse"
          >
            <path d="M0,0 L10,5 L0,10 z" fill="#6b7280" />
          </marker>
        </defs>

        <g font-family="ui-monospace, SFMono-Regular, Menlo, monospace" font-size="12" fill="#374151">
          <%!-- external services --%>
          <rect x="30" y="20" width="170" height="46" rx="6" fill="#eff6ff" stroke="#93c5fd" />
          <text x="115" y="48" text-anchor="middle">ParlayAPI</text>
          <rect x="600" y="20" width="170" height="46" rx="6" fill="#eff6ff" stroke="#93c5fd" />
          <text x="685" y="48" text-anchor="middle">PrizePicks.com</text>
          <%!-- ingestion --%>
          <rect x="20" y="106" width="190" height="52" rx="6" fill="#f0fdf4" stroke="#86efac" />
          <text x="115" y="127" text-anchor="middle">BoardLive.ParlaySocket</text>
          <text x="115" y="143" text-anchor="middle" font-size="10" fill="#6b7280">
            x{length(BoardLive.ParlaySupervisor.sports())} sports, :gun, live
          </text>
          <rect x="590" y="106" width="190" height="52" rx="6" fill="#fefce8" stroke="#fde047" />
          <text x="685" y="127" text-anchor="middle">Python: scheduled</text>
          <text x="685" y="143" text-anchor="middle">ParlayAPI poll, every 10 min</text>

          <%!-- board file + replay/board --%>
          <rect x="590" y="190" width="190" height="56" rx="6" fill="#fefce8" stroke="#fde047" />
          <text x="685" y="210" text-anchor="middle">data/board.db, or</text>
          <text x="685" y="224" text-anchor="middle">board_latest.jsonl</text>
          <text x="685" y="238" text-anchor="middle" font-size="9" fill="#6b7280">
            db preferred when populated
          </text>
          <rect x="590" y="270" width="190" height="44" rx="6" fill="#f0fdf4" stroke="#86efac" />
          <text x="685" y="290" text-anchor="middle">BoardLive.Board</text>
          <text x="685" y="305" text-anchor="middle" font-size="9" fill="#6b7280">
            standard also live as goblin/demon: dropped
          </text>
          <%!-- board:ticks topic --%>
          <rect x="60" y="290" width="330" height="40" rx="20" fill="#f3f4f6" stroke="#9ca3af" />
          <text x="225" y="315" text-anchor="middle" font-weight="bold">"board:ticks" (PubSub)</text>
          <%!-- matcher --%>
          <rect x="270" y="380" width="260" height="66" rx="6" fill="#eef2ff" stroke="#a5b4fc" />
          <text x="400" y="402" text-anchor="middle" font-weight="bold">BoardLive.Matcher</text>
          <text x="400" y="418" text-anchor="middle" font-size="10" fill="#6b7280">
            name_key + market map + devig
          </text>
          <text x="400" y="432" text-anchor="middle" font-size="10" fill="#6b7280">
            tier filter (Control tab), re-checked by push and tab
          </text>
          <%!-- board:matched topic --%>
          <rect x="285" y="480" width="230" height="40" rx="20" fill="#f3f4f6" stroke="#9ca3af" />
          <text x="400" y="505" text-anchor="middle" font-weight="bold">
            "board:matched" (PubSub)
          </text>
          <%!-- UI + archive --%>
          <rect x="60" y="570" width="330" height="80" rx="6" fill="#eef2ff" stroke="#a5b4fc" />
          <text x="225" y="592" text-anchor="middle" font-weight="bold">
            BoardLiveWeb.DashboardLive
          </text>
          <text x="225" y="608" text-anchor="middle" font-size="10" fill="#6b7280">
            Live/Matched/Recommendations
          </text>
          <text x="225" y="622" text-anchor="middle" font-size="10" fill="#6b7280">
            + Parlays/Control/History
          </text>
          <text x="225" y="638" text-anchor="middle" font-size="10" fill="#6b7280">
            + Performance: board.db, Watcher polls 1s
          </text>
          <rect x="450" y="570" width="300" height="52" rx="6" fill="#fdf2f8" stroke="#f9a8d4" />
          <text x="600" y="592" text-anchor="middle" font-weight="bold">BoardLive.Archive</text>
          <text x="600" y="608" text-anchor="middle" font-size="10" fill="#6b7280">
            data lake: data/events/venue=board_live
          </text>
          <rect x="450" y="655" width="140" height="36" rx="6" fill="#f0fdf4" stroke="#86efac" />
          <text x="520" y="678" text-anchor="middle" font-size="10">BoardLive.History</text>

          <rect
            x="610"
            y="655"
            width="140"
            height="36"
            rx="6"
            stroke-dasharray="4 3"
            fill="#f9fafb"
            stroke="#9ca3af"
          />
          <text x="680" y="673" text-anchor="middle" font-size="9">Python ML /</text>
          <text x="680" y="684" text-anchor="middle" font-size="9">backtesting (future)</text>

          <%!-- extension relay: the browser extension (unchanged JS) dials
          into BoardLive.Relay on :8788 -- pickem_bridge.py's own scheduled
          task is disabled and no longer binds anything. --%>
          <rect
            x="590"
            y="380"
            width="190"
            height="44"
            rx="6"
            stroke-dasharray="4 3"
            fill="#f9fafb"
            stroke="#9ca3af"
          />
          <text x="685" y="398" text-anchor="middle">pickem_bridge.py</text>
          <text x="685" y="413" text-anchor="middle" font-size="10" fill="#6b7280">
            retired 2026-09-14
          </text>
          <rect x="590" y="440" width="190" height="60" rx="6" fill="#f0fdf4" stroke="#86efac" />
          <text x="685" y="459" text-anchor="middle">BoardLive.Relay</text>
          <text x="685" y="474" text-anchor="middle" font-size="10" fill="#6b7280">
            live, real traffic on :8788
          </text>
          <text x="685" y="488" text-anchor="middle" font-size="9" fill="#6b7280">
            board+account writes, subset
          </text>
        </g>

        <g stroke="#6b7280" stroke-width="1.5" fill="none" marker-end="url(#arrow)">
          <path d="M115,66 L115,106" /> <path d="M685,66 L685,106" /> <path d="M685,158 L685,190" />
          <path d="M115,158 L150,290" />
          <path d="M685,314 L685,270" /> <path d="M225,330 L340,380" />
          <path d="M685,270 L685,330 L470,405" /> <path d="M400,446 L400,480" />
          <path d="M340,520 L280,570" /> <path d="M480,520 L580,570" />
          <%!-- PrizePicks.com, via the browser extension (unchanged JS,
          not drawn separately): real traffic lands on BoardLive.Relay --
          cut over 2026-09-14, pickem_bridge.py stopped. --%>
          <path d="M770,43 L800,43 L800,470 L780,470" />
          <%!-- BoardLive.Relay also upserts into the same board.db the
          scheduled scrape writes -- board.db's own `source` column tells
          a live row from a scraped one, live naturally winning since
          it's written later. --%>
          <path d="M780,460 L810,460 L810,218 L780,218" />
        </g>
        <g
          stroke="#9ca3af"
          stroke-width="1.5"
          stroke-dasharray="4 3"
          fill="none"
          marker-end="url(#arrow)"
        >
          <path d="M600,622 L520,655" /> <path d="M600,622 L680,655" /> <path d="M520,655 L225,650" />
        </g>
      </svg>

      <h3 class="text-sm font-semibold mt-4 mb-1">What every box and color is</h3>
      <p class="text-xs text-gray-500 mb-2">
        Color is what a box IS, not what it does -- an external service,
        a running Elixir process, a Python process, a plain data file, or
        a PubSub topic (not a process at all) all get their own color so
        the KIND of thing is visible before reading a single label.
      </p>
      <table class="w-full text-sm mb-4">
        <thead>
          <tr class="text-left border-b">
            <th class="py-1 pr-3">Color</th>
            <th class="py-1 pr-3">Means</th>
          </tr>
        </thead>
        <tbody>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#eff6ff;border-color:#93c5fd"
              ></span>
              blue
            </td>
            <td class="py-1 pr-3">
              An external, third-party service -- not part of this app at
              all (ParlayAPI, PrizePicks.com).
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#fefce8;border-color:#fde047"
              ></span>
              yellow
            </td>
            <td class="py-1 pr-3">
              Python, currently running -- either a live process
              (pickem_bridge.py) or a file Python writes on a schedule
              (the scrape, board.db/board_latest.jsonl).
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#f0fdf4;border-color:#86efac"
              ></span>
              green
            </td>
            <td class="py-1 pr-3">
              Elixir. Solid border: live and running. Dashed border
              (BoardLive.Relay only): built and tested, but not currently
              receiving real traffic -- see its own section below for why.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#eef2ff;border-color:#a5b4fc"
              ></span>
              indigo
            </td>
            <td class="py-1 pr-3">
              The two Elixir "hub" pieces everything else routes through:
              the matcher that joins a quote to the board, and the
              LiveView that renders every tab.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#fdf2f8;border-color:#f9a8d4"
              ></span>
              pink
            </td>
            <td class="py-1 pr-3">BoardLive.Archive -- the data lake's write side, specifically.</td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#f3f4f6;border-color:#9ca3af"
              ></span>
              gray pill
            </td>
            <td class="py-1 pr-3">
              A Phoenix.PubSub topic -- a named broadcast channel, not a
              process with state of its own.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">
              <span
                class="inline-block w-4 h-4 rounded border align-middle mr-1"
                style="background:#f9fafb;border-color:#9ca3af;border-style:dashed"
              ></span>
              gray, dashed
            </td>
            <td class="py-1 pr-3">
              Not built, or no longer live -- old history kept for what
              it's worth, or a planned piece that doesn't exist yet.
            </td>
          </tr>
        </tbody>
      </table>

      <p class="text-xs text-gray-500 mb-1">
        Every box, in reading order (top to bottom, left to right):
      </p>
      <table class="w-full text-sm mb-4">
        <tbody>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">ParlayAPI</td>
            <td class="py-1 pr-3">
              The real sportsbook odds feed BoardLive.ParlaySocket connects to.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">PrizePicks.com</td>
            <td class="py-1 pr-3">
              The site itself -- reached two ways below, never scraped or
              driven directly by this app.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.ParlaySocket</td>
            <td class="py-1 pr-3">
              The real, live ParlayAPI websocket client -- one process per
              sport, {length(BoardLive.ParlaySupervisor.sports())} sports, built on :gun.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">Python: scheduled scrape</td>
            <td class="py-1 pr-3">
              Since 2026-10-14, when DataDome blocked this network's IP:
              run/poll_board.py every 10 minutes, reading the PrizePicks board
              off ParlayAPI's prizepicks book (batch_pickem/parlay_board.py)
              into board.db as source "parlayapi", plus pp_line_history, a
              match and closing_lines. batch_pickem/scrape.py's headed-Chrome
              scrape still exists for when the block lifts.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">
              data/board.db, or board_latest.jsonl
            </td>
            <td class="py-1 pr-3">
              The PrizePicks board data BoardLive.Board actually reads --
              board.db preferred whenever it has rows (it includes live
              extension updates), the plain scrape file as a fallback. A
              ParlayAPI standard line also live as goblin or demon is left out.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.Board</td>
            <td class="py-1 pr-3">
              Holds the current PrizePicks board in memory, indexed for
              BoardLive.Matcher to look up against.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">"board:ticks" (PubSub)</td>
            <td class="py-1 pr-3">
              Every live or replayed quote broadcasts here -- ParlaySocket's and Replay's shared output topic.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.Matcher</td>
            <td class="py-1 pr-3">
              Joins a quote to a board row (name + market + tier) and
              devigs it into a fair probability.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">"board:matched" (PubSub)</td>
            <td class="py-1 pr-3">
              Every successful match broadcasts here -- the UI and the archive both subscribe.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLiveWeb.DashboardLive</td>
            <td class="py-1 pr-3">
              This page -- every tab (Live Board, Matched Props,
              Recommendations, Performance, Control, History, Docs).
              Performance reads board.db's account tables, refreshed by
              BoardLive.Performance.Watcher -- not drawn as its own box.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.Archive</td>
            <td class="py-1 pr-3">
              Appends every match to data/events/venue=board_live -- the
              data lake's write side.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.History</td>
            <td class="py-1 pr-3">
              Reads BoardLive.Archive's output back on demand -- the
              History tab's data source, no separate copy.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">
              Python ML / backtesting (future)
            </td>
            <td class="py-1 pr-3">
              Not built -- the placeholder is research/ at the repo root,
              which explains why.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">pickem_bridge.py</td>
            <td class="py-1 pr-3">
              Retired 2026-09-14 -- its scheduled task is disabled, port
              8788 is free, and BoardLive.Relay has taken its place.
              Left in the repo, not running.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3 font-mono text-xs whitespace-nowrap">BoardLive.Relay</td>
            <td class="py-1 pr-3">
              The live receiver for the browser extension's captured
              traffic, port 8788 -- pickem_bridge.py's Elixir replacement.
              Its own section below covers exactly what it does and
              doesn't do (a disclosed, accepted subset).
            </td>
          </tr>
        </tbody>
      </table>

      <h2 class="text-lg font-semibold">Tab status</h2>
      <table class="w-full text-sm">
        <thead>
          <tr class="text-left border-b">
            <th class="py-1 pr-3">Tab</th>
            <th class="py-1 pr-3">Status</th>
            <th class="py-1 pr-3">Depends on</th>
          </tr>
        </thead>
        <tbody>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Live Board</td>
            <td class="py-1 pr-3 text-green-600">live</td>
            <td class="py-1 pr-3">
              BoardLive.ParlaySocket streams {length(BoardLive.ParlaySupervisor.sports())} sports over a real websocket,
              reconnecting on its own backoff schedule when a connection
              drops. See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Matched Props</td>
            <td class="py-1 pr-3 text-green-600">live</td>
            <td class="py-1 pr-3">
              BoardLive.Matcher joins live quotes to BoardLive.Board by
              BoardLive.Names.name_key + BoardLive.MarketMap (a subset of
              markets, not all of batch_pickem/league_markets.py). See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Recommendations</td>
            <td class="py-1 pr-3 text-green-600">live (simplified metric)</td>
            <td class="py-1 pr-3">
              Ranks Matched Props by distance from a coinflip -- not real
              PrizePicks EV (no payout-tier modeling). See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Performance</td>
            <td class="py-1 pr-3 text-green-600">
              live (deposits &amp; withdrawals only: totals, net over time,
              by Chicago month, recent transactions)
            </td>
            <td class="py-1 pr-3">
              BoardLive.Performance reads the deposit and withdrawal rows of
              data/board.db's transactions ledger directly. Updates live off
              BoardLive.Relay's capture and, via
              BoardLive.Performance.Watcher, off any other writer. A daily
              check (pp_account.py --daily, 09:00, or the tab's "Run check
              now" button) reconciles the ledger against PrizePicks.
              pp_account.py's collection (DataDome-bound) stays Python.
              See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Coverage</td>
            <td class="py-1 pr-3 text-green-600">live (matching coverage, not coverage_audit)</td>
            <td class="py-1 pr-3">
              Explains BoardLive.Matcher's real join order and shows
              BoardLive.MarketMap's live table -- NOT a view of
              run/coverage_audit.py's output, which stays Python and isn't
              wired in. See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">Control</td>
            <td class="py-1 pr-3 text-green-600">live</td>
            <td class="py-1 pr-3">
              Tick/match rate (1s poll window) and per-sport on/off, backed by
              BoardLive.ParlaySupervisor's stop_sport/1 and start_sport/1. See below.
            </td>
          </tr>
          <tr class="border-b border-gray-100">
            <td class="py-1 pr-3">History</td>
            <td class="py-1 pr-3 text-green-600">live</td>
            <td class="py-1 pr-3">
              BoardLive.History queries BoardLive.Archive's own output on
              demand -- no new store, the data lake itself. See below.
            </td>
          </tr>
        </tbody>
      </table>

      <h2 class="text-lg font-semibold">The live socket is real now</h2>
      <p>
        <code>BoardLive.ParlaySocket</code>
        (one process per sport, built on <code>:gun</code>) connects to ParlayAPI for real. The streamed set is
        <code>BoardLive.ParlaySupervisor.sports/0</code>
        itself, rendered rather than copied so this paragraph cannot drift from it:
        <code :for={s <- BoardLive.ParlaySupervisor.sports()} class="mr-1">{s}</code>
        --
        {length(BoardLive.ParlaySupervisor.sports())} sports, not all ~40 the key could hold at
        once. The original four were the default set run/stream.py's own
        author had already chosen; that file has since been deleted, so this
        list is now the only place the streamed set is written down.
        <code>basketball_wnba</code>
        was added 2026-09-19 (batch_pickem was recommending WNBA legs this app
        could not see) and
        <code>icehockey_nhl</code>
        on 2026-09-29 (the NHL season started, MLB's ended 2026-09-27).
        Verified directly, not assumed: 685 real rows in 15 seconds across the
        first 4 sports on first connect, zero refusals.
      </p>
      <p>
        <strong>ADDING A SPORT IS THREE CHANGES, NOT ONE</strong>, which is
        what icehockey_nhl cost on 2026-09-29 and what
        <code>BoardLive.ParlaySupervisor</code>
        claimed otherwise until that day. The subscription above only opens the
        socket. The sport is not SEEABLE until
        <code>BoardLive.MarketMap</code>
        holds its feed market keys -- NHL had none, so it would have connected,
        delivered frames and matched zero rows, which reads healthier in every
        aggregate than a sport that is plainly down -- and until
        <code>BoardLive.Matcher</code>'s
        period guard covers the way that sport spells its periods. Hockey
        numbers them (NHL1P, NHL2P) and the old guard matched only
        <code>H</code>
        and <code>Q</code>, so NHL1P's 247 rows -- carrying stat names
        byte-identical to full-game NHL -- would have rematerialised the
        first-quarter units bug in a new sport. All three landed together, with
        a test in <code>parlay_supervisor_test.exs</code>
        that fails if a seventh sport is ever added without a mapping.
      </p>
      <p>
        The same guard was widened a SECOND time in that change, to
        <code>SZN</code>,
        and this one was already live. PrizePicks lists whole-season totals as
        their own leagues --
        <code>NHLSZN</code>, <code>NFLSZN</code>, <code>NBASZN</code>
        -- with the same stat names as the single game, so the units bug runs
        the other way and much further: NHLSZN quotes "Points" at 57.5-128.5
        against a book's 0.5.
        <code>Enum.min_by</code>
        on line distance hid it whenever the player also had a full-game row,
        which is why it had never been seen; on the 2026-09-29 board, 22 of
        NHLSZN's 45 "Points" rows and 36 of its 72 "Goals" rows had no
        full-game sibling, and 156 of its 175 rows are
        <code>standard</code>, so the default tier filter would not have
        screened them either.
        <strong>NFLSZN is the live one</strong>: NFL streams today and NFLSZN's
        "Pass Yards" (3499.5-3999.5), "Pass TDs" (19.5-29.5), "Receiving Yards"
        and "Rush Yards" are all already mapped. It had never produced a bad
        match only because all 47 of its rows are demon or goblin and the
        default tier filter admits neither -- luck, not a guard, and one
        tier-filter click from being untrue.
      </p>
      <p>
        <code>BoardLive.ParlayProtocol</code> is what makes the reconnect
        behavior trustworthy: close code 1013 means two OPPOSITE things
        (resync if the session carried a frame, refusal if it never did),
        and getting that backwards cost the Python collector 120s of a sport
        every time it happened -- 182 times in 28 minutes, measured. Ported
        and tested before the socket ever opened, not discovered by watching
        it misbehave live.
      </p>
      <p>
        <code>algo - stream</code>
        is stopped and its scheduled task
        disabled, so it can't pick up the same <code>PARLAY_API_KEY</code>
        env var and fight this connection for it -- Python is no longer the
        live ParlayAPI collector. <strong>BoardLive.Replay -- the synthetic-fallback GenServer that
        used to fill reconnect gaps -- was removed outright 2026-09-15</strong>
        (see "Found live" below for why). A brief reconnect now means a
        brief gap in ticks, not a fabricated one indistinguishable from a
        real quote.
      </p>

      <h2 class="text-lg font-semibold">Matching: real join, real math, narrower coverage</h2>
      <p>
        <strong>Third revision of this paragraph -- previous two were
        each wrong in a different way, both caught by the same question
        asked twice: "what actually feeds this."</strong>
        BoardLive.Board now
        prefers <code>data/board.db</code>'s <code>board</code>
        table
        (BoardLive.Board.prefer/2, whenever it has any rows at all),
        falling back to <code>data/board_latest.jsonl</code>
        only when it
        doesn't. board.db is a strict superset of the jsonl file by
        construction: <code>batch_pickem/scrape.py</code>
        upserts into <em>both</em>
        on every scheduled run, and (as of the 2026-09-14 cutover below) <code>BoardLive.Relay</code>'s
        live extension capture ALSO upserts into board.db
        (never the jsonl file) whenever the extension tab is open --
        board.db's own <code>source</code>
        column tells a live row from a
        scraped one, live naturally winning since it's written later.
        <strong>Since 2026-10-14 the main writer is a poller, not the
        scrape:</strong> <code>run/poll_board.py</code> (every 10 minutes)
        upserts ParlayAPI's copy of the board as source
        <code>parlayapi</code>, with synthetic <code>pa:</code> ids and no
        wager_sides, and writes board_latest.jsonl as the union of every line
        seen in the last 2 hours -- so board.db is still the superset. A line
        unseen for 2 hours (the feed refreshes parts of itself roughly hourly)
        is set to status <code>removed</code> (which
        this view already filters out) rather than deleted, so it can still be
        graded after its game.
        <strong>Since 2026-10-15 a ParlayAPI standard line that the feed
        also lists as goblin or demon is dropped</strong> -- here and in the
        Python report's <code>parlay_board.live_rows</code>, by one SQL rule
        (<code>NOT_TIER_CONFLICT_SQL</code>) held equal by a test. The feed
        puts one line under two tiers (Shane Drohan's Hits Allowed 2.5 was
        standard, then goblin, then demon in one afternoon, and the 17:00
        report played the stale standard copy); 92 of the live lines at
        18:25 were dropped. A goblin pays less than standard, so the line is
        dropped rather than guessed at.
        Verified on this box, not assumed: switching to board.db took the
        indexed player count from ~1,846 (jsonl only) to 2,487 the moment
        it was preferred.
      </p>
      <p>
        Before the cutover, this needed zero Python changes either --
        <code>prediction/pickem_bridge.py</code>
        was already writing board.db, for its OWN reasons
        (<code>pp_account.py</code>'s
        settlement math and <code>pickem_ui.py</code>'s
        overlay (the Python UI, retired 2026-09-16), both file-based and untouched by which process writes the
        row). Reading it read-only from a second process is exactly
        the same WAL-mode-enabled pattern BoardLive.Performance already
        used for the account tables -- the two now share one
        connection-lifecycle helper, <code>BoardLive.Sqlite</code>,
        after a leaked-connection bug found in Performance would
        otherwise have needed fixing twice.
      </p>
      <p>
        <strong>Cut over 2026-09-14:</strong>
        <code>BoardLive.Relay</code> (its own section below) is now the ONLY
        receiver of the extension's traffic -- pickem_bridge.py is stopped,
        its scheduled task disabled, port 8788 free and reassigned to
        Relay. It writes into the same <code>board</code> table this
        paragraph is about, with the same COALESCE-preserving upsert
        semantics, so nothing already written by Python regresses. See its
        section for exactly what's a faithful subset vs. what's disclosed
        as permanently nil going forward.
      </p>
      <p>
        BoardLive.Names (name matching) and BoardLive.Devig (vig removal)
        are faithful ports of shared/names.py and shared/devig.py -- same
        algorithms, tested against the originals' own hand-computed values.
        BoardLive.MarketMap is NOT a port of <code>batch_pickem/league_markets.py</code>: that table is large,
        hand-curated per league, and per <code>run/coverage_audit.py</code>'s
        own docstring requires judgment an LLM makes ("Player Touchdowns"
        scored a perfect token-overlap match against the wrong market, and
        catching that needed reading comprehension, not a formula). This
        covers the {map_size(BoardLive.MarketMap.known_markets_map())} markets actually observed live across the
        {length(BoardLive.ParlaySupervisor.sports())} streamed
        sports, verified against real stat_type strings pulled from the
        board -- real coverage, deliberately narrower than the full system.
        Both counts are rendered from the modules themselves, so neither can
        go stale the way "17 markets across 4 sports" had by 2026-09-29.
      </p>
      <p>
        The four hockey keys added 2026-09-29 were TRANSCRIBED from
        <code>league_markets.py</code>'s
        own <code>NHL_MAP</code>, not derived here:
        <code>player_shots_on_goal</code>, <code>player_goals</code>,
        <code>player_blocked_shots</code>, <code>player_total_saves</code>
        (<code>player_points</code>
        and <code>player_assists</code>
        already carried NHL, since hockey and basketball spell both stats the
        same). Its ten REJECTED hockey markets are deliberately not reproduced
        -- Power Play Points, Plus/Minus, Time On Ice, Hits, Faceoffs Won,
        Goals Allowed and the rest each have a plausible-looking feed key and
        are rejected there for a reason this app cannot re-derive: no consensus
        book behind them, or a key that does not normalise, or both.
        <code>market_map_test.exs</code>
        pins all of them as nil, so a future commit that "completes" the hockey
        map by pattern-matching names fails a test.
      </p>
      <p>
        Six football keys added 2026-10-10 follow the same transcription rule,
        plus one more because this map has no league dimension and NFL and CFB
        share stat names: a key goes in only if <code>PARLAY_TO_ODDS_MARKET</code>
        already normalises it AND both <code>NFL_MAP</code> and <code>CFB_MAP</code>
        accept its stat. Four are short spellings of yardage markets already
        mapped under their long names (<code>player_rush_yds</code>,
        <code>player_pass_yds</code>, <code>player_rec_yds</code>,
        <code>player_reception_yds</code>), carrying books the long spellings do
        not; two are stats that matched nothing before
        (<code>player_pass_completions</code>, <code>player_kicking_points</code>).
        Left out on purpose: rush/pass attempts and rush+rec yards (CFB_MAP
        rejects them) and the raw <code>player_pass_tds</code> key, which some
        books label "1Q Pass TDs".
      </p>
      <p>
        One trap is worth naming because this map has NO sport dimension:
        <code>league_markets.py</code>
        records that esports/CS2's own <code>player_shots_on_goal</code>
        is labelled "Headshots on Maps 1+2". Adding
        <code>esports_cs2</code>
        to the streamed set would therefore match a CS2 headshot quote against
        an NHL shots-on-goal board row through the same entry. Safe today --
        CS2 is not subscribed, and no non-NHL league on the board uses the
        stat_type string "Shots On Goal" at all (measured 2026-09-29: 340 NHL
        rows, 105 NHL1P, nothing else) -- but adding CS2 means splitting this
        map by sport first.
      </p>
      <p>
        Recommendations ranks by |fair probability - 0.50|, not real
        PrizePicks EV. <code>batch_pickem/price_tiers.py</code>
        prices legs with a playing-time-adjusted probability model
        (confirmed lineups, PA-adjusted for hitters, season-based for
        pitchers) and PrizePicks' own tiered payout multipliers, neither of
        which is ported here. The edge signal is real; the EV framing is
        not attempted.
      </p>

      <h2 class="text-lg font-semibold">The only UI, and tab URLs</h2>
      <p>
        As of 2026-09-16 this app is the only UI. The Python pick'em UI
        (<code>prediction/pickem_ui.py</code>, port 8789) is retired, and
        <code>tailscale serve</code> sends the main hostname's <code>/</code> here.
        Tabs are addressable: <code>/?tab=coverage</code> opens Coverage, and
        switching tabs updates the URL. The coverage audit's phone
        notification links there.
      </p>
      <p>
        Not carried over from the Python UI: the Slip Monitor (live slip
        pricing, credit-spending refresh), device pairing, the Ops page
        (typed instructions for the agent daemon -- ported, then removed the
        same day as never used), live pricing of open lineups, and the
        Grafana link.
      </p>

      <h2 class="text-lg font-semibold">Control panel and the data lake</h2>
      <p>
        The Control tab polls BoardLive.Matcher.stats/0 and
        BoardLive.ParlaySocket.stats/1 every second and computes a rate from
        the delta -- not a running average, so watch for jitter tick to
        tick. Stop/Start call Supervisor.terminate_child/2 and
        restart_child/2 on BoardLive.ParlaySupervisor directly; a plain
        Supervisor supports this for a child registered at init even
        without being a DynamicSupervisor. Stopping and restarting reopens
        the connection fresh -- session_frames and the backoff delay both
        reset, nothing is resumed.
      </p>
      <p>
        <strong>Fixed, found from real use (now moot, kept for the record):</strong>
        stopping a sport used to only stop its ParlaySocket -- BoardLive.Replay
        (the captured-data baseline that existed at the time) kept cycling
        that sport's cached quotes through regardless, unaware the control
        panel had turned it off. Reported live: every sport stopped, NBA
        and MLB kept appearing anyway. Fixed at the time by tagging every
        quote with its sport and having Replay defer to <code>BoardLive.ParlaySupervisor</code>'s
        per-sport on/off state before broadcasting a replayed row. Moot as
        of 2026-09-15: BoardLive.Replay was removed outright (see "Found
        live" below), so stopping a sport now means its ParlaySocket
        process is the only source for it, full stop -- there's no second
        broadcaster left to keep in sync.
      </p>
      <p>
        The tier filter (Standard/Demon/Goblin -- the three tiers actually
        observed on the board; "flash" isn't a <code>tier</code> value in the data, it's
        the separate <code>flash_line</code> column, which BoardLive.Board now reads and
        prefers over <code>line</code> -- a flash sale REPLACES the number you would
        bet rather than annotating it) narrows
        BoardLive.Matcher, not the stream: unchecking a tier means a quote for
        that tier is simply never matched (and so never reaches Matched Props,
        Recommendations, or the archive), while every sport keeps streaming
        untouched. Two independent controls on purpose -- sport on/off is
        about the connection, tier filter is about which board rows count as
        a valid join target.
      </p>
      <p>
        It is enforced TWICE, and the second place is not redundant. Matching is
        the first, above. But BoardLive.Recommendations.Universe is a pool rather
        than a snapshot, so a leg matched while its row was <code>standard</code>
        stays in it after PrizePicks moves that row to <code>demon</code> --
        which is how the app came to recommend demons and goblins on untakeable
        sides for three days. So
        <code>BoardLive.Recommendations.Shortlist.reject_moved_rows/2</code>
        re-checks the live filter against the live board before anything is
        pushed, and its match-shaped twin
        <code>BoardLive.Recommendations.Shortlist.reject_moved_matches/2</code>
        does the same for the Recommendations tab's pool (the tab skipped it until
        2026-10-15 and kept George Kittle Receptions 5.5 as its top standard pick
        after that number had become a demon); it reads <code>BoardLive.Matcher.tier_filter()</code> rather than
        the compiled-in default, so switching Demon on here still works and is
        not quietly vetoed downstream.
      </p>
      <p>
        BoardLive.Archive is the "archived data lake" step from the
        original design, previously entirely missing -- every match
        existed only as a PubSub broadcast and a bounded in-memory list,
        gone on restart. It now appends every match to <code>data/events/date=YYYY-MM-DD/venue=board_live/matched.jsonl</code>,
        the same directory convention run/stream.py's own event log uses,
        so Python's existing tooling has a real place to find this data
        rather than a new format to learn. A plain File.write per match,
        still, rather than a buffered handle -- extend that when a real
        consumer needs the extra throughput, not speculatively.
      </p>
      <p>
        <strong>Each archived match carries its join keys.</strong>
        Alongside the lines and <code>secs_to_game</code>, every row records
        <code>projection_id</code>, <code>player_id</code> and <code>stat_key</code>,
        carried through from board.db. That is what makes the archive answerable
        rather than merely descriptive: <code>projection_id</code> is PrizePicks'
        own key and appears on 100% of <code>graded_legs</code>, so "how did this
        line move, and did it hit" is one exact join instead of a fuzzy match on
        player name and market string -- the comparison shared/identity.py exists
        to make unnecessary. <code>python -m run.timing_edge</code> is the reader:
        line movement bucketed by time to game, scored against the result.
        Rows archived before 2026-09-19 carry no keys and cannot reach a result.
      </p>
      <p>
        Each row also carries <code>over_american</code> and <code>under_american</code>
        -- the two prices <code>fair_prob_over</code> was devigged FROM -- and
        <code>board_source</code>, whether the line came from the 17:00 sweep
        (<code>scrape</code>) or only from what was being watched live
        (<code>live</code>). Keeping a derived probability while discarding its
        inputs makes every later question about HOW it was derived
        unanswerable: what vig the book charged, whether another devig method
        agrees, whether an odd number came from an odd price.
        BoardLive.MoveRecorder writes the same fields to board.db's
        <code>line_moves</code> table, but only when a line or price actually
        CHANGED -- the archive keeps every observation, and the same quote
        re-arrives every few seconds, so replaying it gives 9,063,514
        observations for 79,718 real states (114x). That is what makes it fit
        in SQLite, and it loses nothing: 300 identical rows say what one row
        plus the next row's timestamp says. The result is
        <code>v_edge</code>, a live view answering "how did this line move and
        did it hit" with no build step and nothing to refresh.
        <code>python -m run.backfill_moves</code> rebuilds the table from the
        archive, which stays the authoritative record.
      </p>
      <p>
        <strong>The directory convention was not enough, and the gap cost
        four days.</strong>
        Matching <code>date=/venue=</code>
        got this into the right tree, but every Python reader in <code>shared/eventlog.py</code>
        looked for the literal basename <code>events.jsonl</code>, and this
        app writes <code>matched.jsonl</code>. So from Python the busiest
        venue on the disk read as an EMPTY directory: <code>venue_freshness</code>
        reported it infinitely old and <code>run/doctor.py</code>
        rendered that as "unreadable". Three separate comments -- in <code>install_tasks.ps1</code>,
        <code>run/doctor.py</code>
        and <code>shared/eventlog.py</code>
        -- then concluded from the tooling's own silence that the durable
        log had no replacement at all, while it was quietly writing 284MB
        in a single day. Fixed 2026-09-15: freshness reads either basename
        (<code>_FRESHNESS_STEMS</code>).
      </p>
      <p>
        That fix is scoped to FRESHNESS on purpose. <code>partitions()</code>/<code>replay()</code>
        and <code>run/compact_events.py</code>
        still read <code>events.jsonl</code>
        alone, because these rows carry a different schema (an ISO-8601 <code>at</code>, no <code>ingest_ts</code>, which is what replay
        orders by) and because this app's own Compactor already owns these
        files -- pointing the Python job at them too would put two
        compactors on one file. Reading "has anything arrived lately" needs
        neither: with no <code>ingest_ts</code>
        to parse, the reading falls back to mtime, which for a file being
        appended to right now is the honest answer.
      </p>

      <p>
        <strong>Compaction, size monitoring, and purge (BoardLive.Lake.*)</strong>
        -- the three things a data lake that grows forever eventually
        needs, all now covered without leaving Elixir: <code>BoardLive.Lake.Compactor</code>
        gzips finished (non-today, UTC) partitions across <em>both</em>
        venues -- the direct Elixir equivalent of run/compact_events.py,
        actually broader than it (that job only ever globbed <code>events.jsonl</code>, so it never touched this app's own <code>matched.jsonl</code>). Same safety order as the Python
        original: write the .gz, verify it byte-for-byte against the
        source, and only then delete the original -- a kill mid-job just
        leaves a verified .gz next to its still-there source, and the next
        run's "resumed" path finishes cleanly rather than redoing the
        work. <code>BoardLive.History</code>
        reads either transparently (Erlang's <code>:compressed</code>
        file
        mode is the same gzip format), so a query never has to know or
        care whether a given day has been compacted yet.
      </p>

      <p>
        <strong>Found live: a mismatched .gz used to be a permanent dead
        end.</strong>
        A real ~476MB partition logged "1 failed" on every single hourly
        pass, identically, forever -- something (most likely this app's
        own Compactor racing a one-off manual diagnostic script against
        the same file before the async rewrite below existed) had left a <code>.gz</code>
        that didn't match its source, and the code's only
        response to that was "leave both in place" -- permanently, with no
        path back except deleting the <code>.gz</code>
        by hand. Fixed: the
        source is never touched until AFTER a fresh <code>.gz</code>
        verifies, so a mismatched one is always safe to just regenerate
        rather than give up on. The same bug had a second symptom worth
        naming -- the failing pass's log line read "saved 476878923
        bytes," because a failed result's full source size was being
        summed into the run's totals as if it succeeded. Fixed
        alongside it: only files that actually compressed count toward <code>saved</code>
        now.
      </p>

      <p>
        <strong>Three separate triggers, not just a bare hourly timer:</strong>
        an hourly schedule is the steady baseline, but a server that just
        restarted shouldn't sit for most of an hour before its first pass
        -- init schedules that first tick 60 seconds after boot instead.
        The third is size-driven: <code>BoardLive.Lake.Monitor</code>
        casts <code>Compactor.run_now_async/0</code>
        the moment one of its own scans finds the lake over its warn
        threshold (below), so crossing that line doesn't sit there for up
        to an hour before anything reacts. All three (plus the manual
        "Compact now" button) funnel through the same <code>start_async_run/1</code>, so nothing about the safety story above
        changes based on who asked for the pass.
      </p>

      <p>
        <code>BoardLive.Lake.Monitor</code>
        scans data/events every 5 minutes -- total bytes, raw vs.
        compressed file counts, oldest/newest day on disk -- and flags <code>over_warn?</code>
        against a configurable byte threshold
        (<code>:board_live, :lake_warn_bytes</code>, default 5 GB), shown
        in red on the Control tab so "does not get too big" is something
        observable rather than hoped for -- and, as of the trigger above,
        acted on automatically rather than only ever surfaced. <code>BoardLive.Lake.Purge</code>
        is the manual, explicit release valve: deletes whole <code>date=...</code>
        partitions older than a given day count, real and
        permanent, which is why it only ever runs from a button click
        behind a native confirm prompt (<code>data-confirm</code>) --
        never automatic, unlike compaction, because unlike gzip this one
        genuinely loses history.
      </p>

      <p>
        The History tab is BoardLive.Archive's read side -- a plain module,
        no GenServer, no cache: it opens the day's matched.jsonl on demand,
        filters (player substring, market/tier exact), and returns up to 200
        rows newest-first. Bounded the same way BoardLive.Board is
        (@max_lines_scanned) -- one day's archive already
        reached 18k lines / 4.5MB within about an hour of running, so a full
        day, let alone every day this has ever run, is a real multi-hundred-
        thousand-line file eventually. Recommendations also gained
        Sport/Book Line/Book(s) in the same pass -- Book(s) lists every
        distinct book that priced a leg across the recent match window, not
        just whichever quote happened to match most recently (that quote
        still supplies the displayed line/probability -- this doesn't
        average multiple books into one consensus fair value the way
        batch_pickem/match.py's _consensus_at_line does).
      </p>

      <h2 class="text-lg font-semibold">What the recommendations are chosen FROM</h2>
      <p>
        <strong>They were chosen from almost nothing.</strong> Both the tab and
        the push kept their own rolling list of recent matches and ranked that,
        so "the best play" meant "the best of whatever streamed past in the
        last few minutes". The dashboard's list is capped at 25 rows because it
        also backs the Live Board TABLE, where 25 is the right amount to look
        at -- and the manual push button ranked those 25. The scheduled push
        used a longer window, so the button and the schedule could recommend
        different plays from the same board. batch_pickem reads the WHOLE
        board, which is why its report looked like a different app's output.
      </p>
      <p>
        A rolling list is the wrong SHAPE, and raising the cap only delays it.
        Matches arrive around 17 a second, so any count-bounded list is a
        recency window: a prop quoted twenty minutes ago and not since falls
        off the end however good it was. Tomorrow's NFL is quoted far less
        often than tonight's live MLB, so the list systematically
        under-weighted exactly the slate you have time to bet.
      </p>
      <p>
        <code>BoardLive.Recommendations.Universe</code> is keyed rather than
        queued -- the latest match per (prop, book), in ETS. Its size is
        bounded by how many props the books quote, not by how fast they quote
        them, and nothing ages out for being unpopular. Measured on one live
        board: 25 and 441 props under the old shapes, 1,164 here. Both the tab
        and the push now read it, so they cannot disagree. What still ages out,
        because it must: a game that has started, a quote over three hours old,
        and -- since 2026-10-02 -- a leg whose board row has
        MOVED TO ANOTHER TIER since the match was made.
        <strong>A ParlayAPI board row leaves at kickoff itself</strong>
        (since 2026-10-15; scraped and extension rows keep 30 minutes): that
        feed drops a PrizePicks line when its game starts, so a row still
        there is the pregame line, and the quotes it matched were in-game --
        novig's live Cooper Kupp alternates against PrizePicks' pregame 22.5
        were that night's largest edges, and in a game's first 30 minutes
        such a match would have ranked first. Time to game is also counted from the
        moment the pool is read, not from when the quote was matched, so a
        prop no book re-quoted cannot read as upcoming after it started.
      </p>
      <p>
        That last one is the price of a pool instead of a queue, and it was
        reported three times before it was found: the app kept recommending
        demons and goblins on a side PrizePicks will not accept. A match is a
        snapshot of one quote against one board row at one instant, and
        PrizePicks moves rows between tiers through the day -- that is what a
        demon IS, a line moved against you. The pool held the snapshot taken
        while the row was <code>standard</code> and the shortlist ranked it hours
        later with the side that was legal then. Measured on the live node:
        <code>Hampus Lindholm Points 0.5</code> sat in the pool as
        <code>standard</code> (22:06:03Z) while the board had it as
        <code>demon, wager_sides over</code>, and the push said UNDER.
        <code>BoardLive.Recommendations.Shortlist.reject_moved_rows/2</code> now
        re-reads BoardLive.Board for every leg at RECOMMENDATION time -- the only
        moment that matches when the bet is actually placed -- and drops it if
        the row has vanished from that number, changed to a tier the matcher is
        not configured to accept, or no longer takes that side. It is applied in
        BOTH the parlay pipeline and <code>best_single/1</code>, which are
        separate paths; screening only the first left the headline bet exposed.
        The TAB ranks raw matches, not legs, so it went unchecked: it kept
        showing a row the push had already dropped, for up to the pool's three
        hours. <code>reject_moved_matches/2</code> now screens the tab's pool on
        every five-second refresh.
      </p>
      <p>
        The tab recomputes on a five-second timer rather than per render.
        Ranking 1,200 props means consensus across books, a best leg per
        player, then every parlay combination -- doing that inside render/1 put
        a half-second GC on the mount path. It also reads better: recomputing
        four times a second made the table flicker between near-identical
        rankings while you were trying to read it.
      </p>

      <h2 class="text-lg font-semibold">What stands behind a pushed number</h2>
      <p>
        <strong>The selection rule used to seek out bad data.</strong>
        BoardLive.Matcher emits one match per (board row x book quote), so a
        prop quoted by seven books arrives as seven matches, and
        <code>best_leg_per_player/1</code> chose among them with
        <code>max_by(line_edge)</code> -- which is exactly "the book that
        disagrees most with PrizePicks". The book that disagrees most is
        usually the one that is wrong. Measured on the live board: of 229
        props with three or more books, 78 (34%) were topped by a quote a
        full point or more off the median. The worst were corrupt rather than
        soft -- <code>underdog</code> quoting 0.5 for a pitcher's strikeouts
        while six books sat at 5.5-6.5, priced at -159 to -278 (a real "over
        0.5 K" is about -3000). That leg ranked first, with edge 11.0, and
        recommended UNDER while four honest books said OVER.
      </p>
      <p>
        <strong>And underdog was never a book at all.</strong> Underdog and
        Sleeper are pick'em apps like PrizePicks. ParlayAPI's REST rows flag
        them <code>is_dfs_flat_payout</code> and batch_pickem drops them as
        circular, but the websocket rows carry no such flag, so this app
        admitted them as sportsbooks -- 13-58% of all line_moves observations
        a day until 2026-10-15. <code>BoardLive.ParlayProtocol</code> now
        rejects them by name (the same list as Python's
        <code>parlayapi.DFS_BOOKS</code>, held equal by a test).
      </p>
      <p>
        <code>BoardLive.Consensus</code> collapses a prop's books first:
        newest quote per book, anything over 30 minutes old dropped, outliers
        more than a point off the median rejected once three books have an
        opinion, and the representative is the book NEAREST the consensus --
        not the softest. Every leg then carries how many books stood behind
        it and how far apart they were, graded HIGH / MED / LOW on
        batch_pickem/daily.py's own <code>_confidence</code> rules, and EV is
        de-rated by the same <code>_CONF_WEIGHT</code> (1.0 / 0.72 / 0.45) for
        ranking. The raw EV shown is untouched -- the de-rating decides order,
        never the number you check.
      </p>
      <p>
        <strong>Two checks need no second book, and 55% of props have only
        one.</strong> Both were found on 2026-09-22 by diffing this against
        batch_pickem. First, a quote's own two prices must form a market:
        implied(over) + implied(under) has to land in 1.00-1.25. Across
        19,302 quotes in one 12h window every traditional book sat at
        1.07-1.12 (p90 1.08), while the peer-to-peer exchanges
        <code>novig</code> and <code>prophetx</code> put 41-45% of their
        quotes above 1.25 -- a resting order nobody has taken is not a price.
        novig had Shakira Austin Points 17.5 at over -111 / under -2122
        (overround 1.481); devig divides that margin out proportionally, so
        the coin-flip over became 0.355 and the UNDER became a 38.8% edge
        that was this app's top recommendation that day. Second, a book line
        of 0.5 against a board line of 2.5 or more is the book's
        TO-RECORD-ONE market, not a rung on the same ladder -- 238 such rows
        in the same window (144 NFL receiving yards, 84 MLB pitcher
        strikeouts), including Jakobi Meyers Receiving Yards 36.5 matched to
        draftkings 0.5 for an edge of 72.0. Ordinary displacement is left
        alone: a book at 5.5 against a PrizePicks 4.5 is a genuinely softer
        line, and pricing that gap is the point. The two together drop 23% of
        quotes but leave only 1% of props with no book at all; rejected books
        are named in the leg rather than disappearing.
      </p>
      <p>
        <strong>A push will now say there is nothing worth sending.</strong>
        It previously led with "Best play: -15.5% EV" and a 47.4% single,
        because it ranked what was available and sent the top regardless of
        whether the top was worth having. On a quiet board the best available
        play is routinely a losing one. Singles must clear a coinflip and
        parlays must be +EV; when nothing does, that is the message.
      </p>
      <p>
        <code>BoardLive.Lineups</code> adds the other half: a prop on a
        scratched player is not a bet with bad odds, it is a void that
        re-prices the entry a size down. <code>run/sync_lineups.py</code>
        writes MLB's posted batting orders and probable pitchers into
        board.db every 30 minutes and this reads them. Three answers, not two:
        <code>:unconfirmed</code> (MLB, lineups posted, player absent) is
        dropped from the push, while <code>:unknown</code> -- every league
        with no lineup feed, which is all of football -- prints nothing,
        because treating it as a scratch would empty the push every Sunday.
      </p>
      <p>
        <code>BoardLive.TierProb</code> reads the graded archive the way
        shared/boardedge.py does, so a goblin or demon leg is priced off how
        often that tier actually lands rather than off the inferred constant
        in batch_pickem/payouts.py -- a gap worth about 9 EV points on a
        2-pick when the archive is thick enough to measure. Below 20 graded
        games it says "inferred" rather than pretending.
      </p>

      <h2 class="text-lg font-semibold">The Paper tab: a leg rate is not money</h2>
      <p>
        <code>run/shadow.py</code> has graded what the recommenders SAID since
        2026-09-26, and it scores <strong>legs</strong> -- it says so in its own
        docstring. An entry is all-must-hit, so a leg rate does not convert to a
        return: goblin legs land about 66% of the time across 339 games, and a
        real 3-pick containing one pays 3.5x, which loses 41%. Reporting the 66%
        beside that is a fact implying a falsehood.
      </p>
      <p>
        So <code>shared/paperstore.py</code> records the <strong>entry</strong> --
        its legs, its size, the multiplier it needed and the one it would have
        been paid -- at 17:25, before the games, and settles it against
        <code>graded_legs</code> at 11:05 the next morning once
        <code>settle_outcomes</code>, <code>settle_espn</code> and
        <code>backfill</code> have written the ground truth. Recorded before the
        outcome exists, so nothing is tuned on it. One flat unit per entry: a
        return per recommendation, not a bankroll. The Paper tab reads those rows;
        the Performance tab next to it is the REAL ledger, in dollars.
      </p>
      <p>
        Three distinctions the arithmetic turns on, each of which has produced a
        wrong number here before. A <strong>push</strong> voids the leg and
        re-prices the entry at the rung for its surviving size -- counting pushes
        as losses is how reported ROI once read &minus;16.6% against a real
        &minus;7.1%. An <strong>ungradeable</strong> entry is unknown rather than
        lost, and is excluded from both sides of the ROI, because folding unknowns
        in makes the record look worse the LESS of the board can be graded -- it
        means "no outcome for some leg YET" and is retried on every settle pass,
        while <strong>unresolvable</strong> is the one that means never: a leg
        recorded before <code>game_date</code> existed, whose date only a pruned
        <code>board</code> row could supply. Both stay in grade%; neither is
        priced. Separately, and for a different reason,
        <strong>slates newer than two days are left out of the ROI</strong>:
        an entry is lost on its first leg known to have missed and won only once
        every leg has an outcome, so a slate still being graded contributes its
        losses before its wins -- measured win rate 6.9% at 0&ndash;1 days old
        against 16.1% at 8+, monotonic through the middle. That window is
        <code>SETTLE_MATURITY_D</code> in <code>shared/paperstore.py</code> and
        <code>BoardLive.Paper.maturity_d/0</code> here, deliberately the same
        number so this tab and <code>python -m run.paper</code> cannot quote two
        different returns for one archive. And
        <code>over_hit</code> is recorded from the over's point of view always, so
        an under read directly off it yields exactly its own complement.
      </p>
      <p>
        <strong>The grade% column matters as much as the ROI.</strong> It read
        0% for promo, WNBA and Dota2 on the first eighteen entries against edge's
        67%, and the reason was a settlement bug rather than a fact about the
        board: grading matched the exact LINE against a <code>graded_legs</code>
        row, so a flash sale -- by definition a line no sportsbook quotes -- had
        nothing to match. Fixed 2026-09-30 by comparing the player's ACTUAL
        VALUE, which does not depend on the line: Stafford's 327 passing yards
        grades a 0.5 flash line as easily as a 229.5 one. What remains behind a
        low grade% is ordinary coverage -- 33 of 34 unmatched legs had no outcome
        recorded for that player on that date, including esports, which has no
        outcome feed at all, and season-long totals (NHLSZN quotes points at
        57.5-128.5) that no single game can settle. Those close as coverage
        improves, so the tab names them above the returns rather than omitting
        them.
      </p>
      <p>
        <strong>The feedback is off-only.</strong>
        <code>run/paper.py --suppressed</code> names sections measured as clearly
        losing over at least 30 settled entries, and
        <code>batch_pickem/daily.py</code> drops them, recording the reason so an
        absent play explains itself. Nothing can promote a section, raise a stake
        or enable an alert -- that is <code>shared/alerts.py</code>'s rule, and the
        reason is that "this looks profitable in the record" is the claim this
        project has been wrong about most often. Losing is the easier thing to
        establish: a negative return over 30 entries is evidence, a positive one
        is a coin that came up heads.
      </p>

      <h2 class="text-lg font-semibold">Push top 3: why the correlated pairs are not in it</h2>
      <p>
        The Recommendations tab can send a shortlist to the phone --
        <code>BoardLive.Recommendations.Shortlist</code>
        ranks every 2- and 3-leg Power parlay it can build by trust-adjusted
        EV and sends the best few, sharing no player between them, plus the
        single highest-edge leg for reference. <code>BoardLive.Notify</code>
        posts it to the same ntfy topic shared/notify.py uses (read from
        config.local.json, so rotating the topic does not need a service
        reinstall).
      </p>
      <p>
        <strong>A RANKING, not one per size</strong>, and the difference is
        the whole list: it used to emit exactly one entry per size however
        good or bad they were, which is a fixed shape rather than a ranking
        and is why this and batch_pickem's report never resembled each other.
        The selection is greedy -- take the best entry, remove the players it
        used, ask again -- because building every parlay once and discarding
        the overlaps produced ONE entry, every candidate having been drawn
        from the same dozen legs.
      </p>
      <p>
        <strong>The same-team pairs above are deliberately excluded, and this
        is the reason the two sections never overlap.</strong>
        <code>Correlation.candidate_pairs/2</code>
        groups by team -- it looks for SAME-team legs, because that is where
        positive correlation lives. <code>ParlayBuilder.possible_parlays/2</code>
        filters every combination through <code>multi_team?/1</code>, which
        REQUIRES two or more distinct teams. They are opposite shapes on
        purpose.
      </p>
      <p>
        The reason is the EV arithmetic, not the layout. Both modules price a
        parlay as the product of each leg's own devigged probability -- pure
        independence. That is roughly defensible across different games and
        plainly wrong inside one, where the outcomes move together. So a
        correlated pair priced this way would report an EV that is too high,
        in the confident direction. On screen that caveat sits in the
        surrounding text; in a push there is no surrounding page, which is why
        the message carries the independence warning in its own body and why
        a same-game stack is never sent at all.
      </p>
      <p>
        <strong>That last paragraph described the app before 2026-09-21 and
        no longer does.</strong>
        <code>BoardLive.Recommendations.Correlations</code>
        reads the lift measured from the graded archive --
        <code>P(both hit) / (P(a) x P(b))</code>
        over ~1.5M pairs, pooled by RELATIONSHIP rather than by pair, because
        pair-specific lifts do not replicate (split-half r = 0.027).
        same_player 1.33, same_team 1.189 as first measured on 2026-09-21. It
        is re-measured every morning, and once football and NBA filled the
        archive standard same_team fell to 1.020 (2026-10-20, split halves
        1.032 / 1.010), inside the 0.02 band treated as independence, so
        standard teammates now get no boost at all (pooled across sports -- in
        football it hides two opposite effects: a QB with his own receiver
        measures ~1.15 and a QB with his own running back ~0.93, both
        replicating; see FINDINGS.md §4), and every entry now carries
        <code>joint_prob_independent</code>
        beside <code>joint_prob</code>
        so both numbers travel together. What remains true is the
        SHORTLIST's own exclusion: it still declines to send a same-game
        stack, and <code>ParlayBuilder</code>
        still requires two distinct teams.
      </p>

      <h2 class="text-lg font-semibold">When the push actually goes out</h2>
      <p>
        <code>BoardLive.Recommendations.Pusher</code>
        has two independent schedules, and the distinction is the whole reason
        the second exists: <strong>"Every" answers how often, "At" answers
        when.</strong>
        An interval's phase is set by whenever the service last restarted, so
        "every 4 hours" lands at 16:40 one day and 20:40 the next and can never
        be relied on to arrive beside the 17:00 batch. A fixed time can. Both
        may be on at once; either may be empty, and empty is the default --
        the app has pushed nothing on its own unless a schedule was set.
      </p>
      <p>
        Times are <strong>LOCAL</strong>, the same wall clock
        <code>BoardLive.Lineups</code>
        reads the board's dates on, because a slate belongs to a local evening
        and UTC would move the push an hour twice a year. A slot fires at most
        once a day: the tick runs every 60 seconds, so without that a 17:00
        time would fire every minute until midnight. Adding a time that has
        already passed marks it done rather than firing immediately -- asking
        for 17:00 at 19:00 means tomorrow's 17:00. And a slot more than
        <code>@grace_minutes</code>
        late, because the service was down, is skipped rather than sent: a
        17:00 recommendation delivered at 23:00 describes games that have
        finished. The skip is logged, because "my 17:00 push never came" needs
        an answer.
      </p>
      <p>
        The suppression rule still applies to both: a run that would repeat the
        previous shortlist sends nothing. An unchanged board stays quiet.
      </p>
      <p>
        <strong>Pause is a master switch, not a setting to retype.</strong>
        Going quiet for an evening by clearing the times means typing them back
        from memory afterwards, and a schedule reconstructed from memory is one
        that quietly loses a slot -- so pausing keeps the interval and the
        times exactly as they are and simply sends nothing. A time that comes
        round while paused is CONSUMED, not queued: resuming at 17:30 must not
        fire the 17:00 that was deliberately silenced, and resuming also
        restarts the interval clock so four hours of silence do not cash in at
        once. The state persists, so a restart does not quietly un-pause.
      </p>

      <h2 class="text-lg font-semibold">Narrowing what the tab offers</h2>
      <p>
        <code>BoardLive.Recommendations.Filters</code>
        adds three controls above the Recommendations tables: an hour cap on
        how far out a leg's game may be, an entry size (2 or 3), and whether
        an entry must contain a measured correlated pair, must contain none,
        or either. <strong>All three are off by default and the tab says so
        out loud</strong>
        -- a filter left on from an hour ago looks exactly like a quiet board,
        and the banner exists so those two are never confused. The phone push
        sends what the screen is showing, and names the narrowing in the
        message body, because a notification read on a lock screen has no
        dropdown next to it.
      </p>
      <p>
        Two properties are enforced rather than trusted. <strong>The filters
        narrow and never widen</strong>: <code>legs</code>
        cannot reach past Shortlist's measured <code>@sizes</code>
        of 2..3, so no UI control can route around the finding that 4- and
        6-leg entries lost money. And <strong>they filter before the entries
        are selected, never after</strong>
        -- rejecting a finished entry would take the best one, discover it was
        the wrong kind, and return nothing while qualifying entries sat behind
        it, which is the filter-then-select inversion that has emptied this
        push twice. The hour cap is applied to the LEG pool before
        ParlayBuilder truncates; the correlation test is applied to the
        candidate list before <code>max_by</code>.
      </p>
      <p>
        A filter is a view, so it never reprices anything: the measured
        correlation lift is applied to whatever survives regardless of the
        dropdown, because a control that changed a displayed EV would make the
        app report the same bet two different ways. The size and correlation
        filters also leave the "best single leg" line alone -- a lone leg has
        neither a size nor a pair, and blanking it would read as "nothing is
        good" when the honest answer is "you asked about parlays". The hour
        cap does apply to it, because a single leg does have a game time.
      </p>

      <h2 class="text-lg font-semibold">Possible parlays: real payout math, not real correlation</h2>
      <p>
        <code>BoardLive.Payouts</code>
        ports batch_pickem/payouts.py's Power multiplier table --
        <strong>measured off real placed entries</strong>
        (2-pick $20 -> $60, i.e. 3.0x; 3-pick $20 -> $120, i.e. 6.0x), not a
        published rate card. Only Power is ported; Flex isn't, because
        payouts.py's own comment says its Flex table was "REACHED BY NOTHING
        LIVE, and NEVER OBSERVED" -- porting unverified numbers into a
        second codebase wouldn't make them any more real.
      </p>
      <p>
        <code>BoardLive.Correlation</code>
        is honestly NOT research/correlation.py, and doesn't claim to
        be. That module measures actual joint-hit rates from a FULL MLB
        SEASON of per-game logs (MLBStats().dated_stat_series, aligned by
        date, Pearson correlation, requiring 25+ shared games per pair) --
        genuine empirical work that needs a season of history and an MLB
        Stats API client this app has neither of. Porting that whole
        pipeline blind wasn't a reasonable scope tonight. What IS built:
        same team is flagged as a correlation CANDIDATE -- exactly the
        structural signal correlation.py exists to verify -- and each
        pair's joint probability is computed assuming INDEPENDENCE
        (p1 x p2), explicitly not a measured joint rate.
      </p>
      <p>
        This matters in a specific, sayable direction: correlation.py's own
        thesis is that positively-correlated teammates hit their overs
        TOGETHER more often than independence predicts (a "lift" > 1). If
        that's true, the real joint probability is HIGHER than p1 x p2, so
        assuming independence UNDERSTATES true EV rather than overstating
        it -- conservative, not optimistic. Still a labeled simplification:
        the Possible Parlays table's Joint Prob column is independence-
        assumed on every row, and nothing here has verified whether any
        specific pair is actually correlated at all.
      </p>
      <p>
        Each player contributes only their single best (highest-edge)
        currently matched leg to a pair -- pairing every market against
        every other market for the same two players would multiply
        combinations for no real gain, so "this team's two best current
        edges" is the actual claim being made, not "every possible
        same-team combination."
      </p>
      <p>
        <code>BoardLive.ParlayBuilder</code>
        is the deliberate OPPOSITE of the same-team table: general 2-to-6-leg
        parlays that REQUIRE at least 2 different teams, so a suggestion is
        never quietly a same-game stack. Every leg is still priced
        independently (same caveat, compounding with each extra leg --
        a 6-leg parlay's joint probability rests on 6 unverified
        independence assumptions multiplied together, not 1). Combinations
        are drawn from only the top 12 legs by edge, capped, not exhaustive
        -- C(20, 6) is 38,760, and ranking by edge first means the legs
        worth combining are the ones actually combined.
      </p>
      <p>
        All three Recommendations sections (single-leg, same-team pairs,
        cross-team parlays) share one sport filter now, the same
        filter_by_sport/2 + stream_filter component Live Board and Matched
        Props use -- "by stream" applies uniformly across the app, not just
        where it was first built.
      </p>

      <h2 class="text-lg font-semibold">
        Performance: deposits &amp; withdrawals in Elixir, collection in Python, and a live update
      </h2>
      <p>
        <strong>Deposits and withdrawals only (since 2026-09-16).</strong>
        The tab briefly carried stake-based profit, ROI, record and a
        by-entry-type table; they were removed at the user's request, and
        they told a different story from the cash anyway ($568 of promos
        turned a -$101 betting result into +$467 withdrawn over deposited).
        <code>BoardLive.Performance.money_rows/0</code>
        reads every <code>deposit</code>
        and <code>withdrawal</code>
        row of the <code>transactions</code>
        ledger once; <code>money_summary/1</code>, <code>money_by_month/1</code>
        and <code>money_curve/1</code>
        aggregate that one read, so the
        tiles, chart and table never disagree. Net is withdrawn minus
        deposited. Months are Chicago calendar months via <code>BoardLive.LocalTime</code>,
        not SQLite's UTC <code>strftime</code>, which had filed evening
        transactions on a month's last day under the next month. The chart
        is server-rendered SVG with no JS dependency.
      </p>
      <p>
        <code>BoardLive.Performance</code>
        reads <code>data/board.db</code>
        directly and read-only, via <code>exqlite</code>
        -- the same SQLite database <code>shared/accountstore.py</code>
        already writes (WAL mode, which is what makes a second process
        reading concurrently with Python's writer a supported thing to do,
        not a workaround). Collection stays Python for the same reason the
        board scrape does: <code>pp_account.py</code>
        reads <code>/users/current</code>
        and <code>/v1/entries</code>
        through a headed, DataDome-fingerprinted Chrome
        profile, which the Elixir ecosystem has no equivalent for -- that's
        a constraint on the MECHANISM (browser automation defeating a TLS-
        fingerprint-bound bot check), not on the language, and it doesn't go
        away by asking whether the poll runs "in Python" versus "as a
        background process": it already IS a background process
        (a scheduled poll, decoupled from any interactive session) and
        still needs that browser regardless.
      </p>
      <p>
        <strong>Live transaction capture (added 2026-09-15).</strong>
        What makes the tab real-time: <code>BoardLive.Relay</code>
        gained real transaction capture the same day
        (<code>BoardLive.Relay.Transactions</code>'s
        detection heuristic --
        the endpoint has no fixed name, discovered the same way <code>pp_account.py</code>'s own
        <code>discover_transactions()</code>
        found it, by watching what
        the transaction-log page fetches rather than guessing a URL -- and <code>BoardLive.Relay.Store.record_transactions/3</code>,
        a full port
        of <code>accountstore.record_transactions/2</code>'s
        upsert, not a
        labeled subset like the board/entries writes). Every write
        broadcasts on <code>BoardLive.Relay.Store.topic/0</code>,
        and this
        page is subscribed -- a real deposit or withdrawal updates the
        table the moment it's captured, no reload, no polling interval.
      </p>
      <p>
        <strong>The daily check, and streaming from every writer (added
        2026-09-16).</strong>
        The live capture only sees ledger pages the browser happens to
        fetch, and can store a withdrawal while it is still pending. So
        <code>pp_account.py --daily</code>
        (the <code>algo - account batch</code>
        task, 09:00) no longer just re-writes this and last month's ledger:
        <code>accountstore.reconcile_transactions</code>
        compares each month PrizePicks returns against what's stored --
        missing rows added, changed rows (kind/amount/status/created_at)
        updated, rows stored but no longer listed reported and never
        deleted -- then checks lifetime deposits from <code>/users/current</code>
        against the ledger's sum and walks further back when the ledger
        is short. The result lands in the <code>runs</code>
        table (job <code>account_batch</code>, metrics key <code>reconcile</code>), which
        <code>BoardLive.Performance.last_reconcile/0</code>
        reads back into the tab's "Daily check" panel.
        Its "Run check now" button calls <code>BoardLive.Performance.Reconcile</code>,
        which runs <code>schtasks /run</code>
        on that same task rather than
        launching Python itself: this app is a LocalSystem service with no
        desktop, and the check needs the headed, signed-in Chrome (so it
        also needs the Windows user logged in). Because that Python
        process writes board.db from outside this VM, no in-VM broadcast
        can announce its corrections -- <code>BoardLive.Performance.Watcher</code>
        polls <code>BoardLive.Performance.fingerprint/0</code>
        (counts plus newest <code>ingest_ts</code>
        per account table, and the newest run's status) once a
        second and broadcasts <code>:performance_updated</code>
        when it changes, so every section of the tab -- months, balance
        snapshots, entries, the check's result -- refreshes on its own.
      </p>

      <h2 class="text-lg font-semibold">Found live: the old event log going stale</h2>
      <p>
        <code>data/events/date=*/venue=parlayapi/</code>
        was the file <code>run/stream.py</code>'s <code>algo - stream</code>
        used to write, before it was retired in favor of <code>BoardLive.ParlaySocket</code>. BoardLive.Replay was built to read it
        as a "real captured data" baseline assuming something kept it
        growing forever. Once <code>algo - stream</code>
        stopped, that file
        froze -- and nothing noticed for hours, because a frozen file still
        parses and still yields 400 rows that look exactly like real
        captured quotes, just growing more stale by the hour while
        Replay kept stamping them <code>at: DateTime.utc_now()</code>
        as if
        fresh. Same failure shape as the nonsensical-line and NBA/MLB-still-
        streaming-after-Stop bugs fixed earlier: something that looks live
        and quietly isn't. Fixed by checking the file's own mtime before
        trusting it -- older than 10 minutes (comfortably longer than any
        gap a genuinely running collector leaves) is now treated the same
        as "no file at all," falling back to BoardLive.Ticker's honestly-
        synthetic data instead of confidently-wrong old real data.
      </p>
      <p>
        <strong>Deleted 2026-09-14</strong>
        (~276MB across three date= partitions): with the freshness check
        above, this file had not been usable as a live-ish source since
        algo - stream retired, and nothing on either side of the stack
        (Python or Elixir) reads it for anything else -- it was purely
        retired history taking up disk space. Removed with a plain,
        targeted <code>rm -rf</code>
        of the <code>venue=parlayapi</code>
        subdirectories only, leaving each date='s <code>venue=board_live</code>
        partition (BoardLive.Archive's live output) untouched. Not run
        through <code>BoardLive.Lake.Purge</code>: that module deletes a
        whole <code>date=</code>
        directory, both venues together, which would
        have taken the live board_live history down with it for any date
        the two venues shared.
      </p>
      <p>
        <strong>BoardLive.Replay removed outright, 2026-09-15.</strong>
        Deleting the file above left it permanently on its synthetic-only
        path -- and asking "do we even need this anymore" out loud surfaced
        something worse than unused: BoardLive.Matcher can't tell a
        synthetic tick from a real one. Both broadcast to the same <code>"board:ticks"</code>
        topic in the identical shape, so a fabricated
        quote (Ticker's five hardcoded players) could get joined against
        the REAL PrizePicks board and broadcast on <code>"board:matched"</code>
        indistinguishable from a genuine signal -- feeding Matched Props and
        Recommendations. That was a defensible tradeoff back when it covered
        for a live socket that hadn't been built yet; with
        BoardLive.ParlaySocket now the real, reliable, reconnecting source
        across all 4 sports, it was just risk with no remaining upside.
        Removed: the GenServer, the file-scan/staleness-gate machinery
        (moot once there's no file to scan), and BoardLive.Ticker (its only
        remaining caller). Its two pure, load-bearing functions --
        <code>real_two_sided_player_prop?/1</code>
        and <code>to_quote/1</code>
        -- are NOT vestigial fallback logic, though: BoardLive.ParlaySocket
        calls them on every real row to decide what counts as a price and
        to shape it into a quote, so they moved to <code>BoardLive.ParlayProtocol</code>
        (the module that already held the rest of the live socket's pure
        logic) rather than disappearing with the rest of the file.
      </p>

      <h2 class="text-lg font-semibold">
        BoardLive.Relay: the extension's receiver, now live on 8788
      </h2>
      <p>
        <code>prediction/pickem_extension</code> (hook.js/relay.js) is already
        JavaScript -- there was never anything to port there. What WAS
        Python is <code>prediction/pickem_bridge.py</code>, the local
        WebSocket server the extension used to dial into
        (<code>ws://127.0.0.1:8788</code>, raw JSON text frames, no auth) --
        now retired, replaced by BoardLive.Relay on that same port and
        address. That receiver never had a DataDome constraint: it doesn't
        drive a browser, it just accepts a connection FROM one, so it was
        a clean candidate to move -- unlike the board scrape and
        pp_account.py below, which do and stay Python.
      </p>
      <p>
        <code>BoardLive.Relay.Handler</code>
        (a raw <code>WebSock</code>
        connection, upgraded by <code>BoardLive.Relay.Plug</code>
        on its own
        Bandit listener) receives the exact same frame shapes relay.js
        already sends and now replicates all three of pickem_bridge.py's
        stated jobs: raw capture (bounded per-body and per-run, same
        256KB/64MB limits), slip capture (the fixed <code>slip_latest.json</code>
        path <code>prediction/price_slip.py</code>
        reads), and -- as of the second
        pass -- board upserts into <code>data/board.db</code>'s <code>board</code>
        table plus <code>account_snapshots</code>/<code>entries</code>
        writes. <code>BoardLive.Relay.Stats</code>
        gives the Control tab live counters
        the same way every other GenServer here does.
      </p>
      <p>
        <strong>The board/account writes are a labeled SUBSET, not a full
        port -- here's exactly what's missing and why each part is safe
        to skip:</strong>
      </p>
      <ul class="list-disc pl-5">
        <li>
          <code>shared/identity.py</code>'s
          player/game resolution (825 lines,
          two-pass crosswalk that explicitly REFUSES to guess an ambiguous
          identity) is NOT run -- board rows are written with <code>player_id</code>/<code>game_id</code>
          left nil. This isn't a shortfall: <code>boardstore.upsert/3</code>'s
          own comment calls that resolution "an
          enrichment, not a gate" (a resolver fault there never costs a
          board row in Python either), and BoardLive.Board never reads
          those two columns at all -- it matches purely on
          BoardLive.Names.name_key, independent of identity.py entirely.
          COALESCE semantics on every upsert mean a row Python's own
          bridge already resolved in full is never regressed to nil by a
          later Elixir write of the same projection_id.
        </li>
        <li>
          Several <code>entries</code>
          columns -- <code>payout_ladder</code>, <code>pick_protection</code>, <code>is_perfect_lineup</code>, <code>promo_tag</code>, <code>first_settled_at</code>, <code>cashed_out_at</code>, <code>leg_ids</code>, <code>raw</code>,
          <code>code</code>
          -- real business logic <code>shared/accountstore.py</code>'s
          own read side (<code>performance/1</code>, <code>pnl/1</code>
          --
          neither ported) depends on getting right, and nothing in <code>BoardLive</code>
          reads any of them. Left nil, COALESCE-preserved on every
          UPDATE the same way.
        </li>
        <li>
          <strong>Not safe to skip, disclosed anyway:</strong>
          the <code>entry_legs</code>
          table (needs the same JSON:API <code>included</code>
          resolution <code>accountstore.record_legs/2</code>
          does) goes permanently empty for any entry captured from
          2026-09-15 on -- and unlike the columns above, nothing backfills
          this one. <code>pp_account.py</code>'s
          own daily batch explicitly can't (<code>_entries_pages</code>
          returns only <code>data</code>, not <code>included</code>
          --
          the bridge was the only path that ever saw legs), and <code>shared/payoutaudit.py</code>
          reads <code>entry_legs</code>
          for its
          same-team-aware payout audit, so that audit's coverage quietly
          stops growing past this date. Found while investigating a
          cleanup, not before the cutover -- worth knowing if you rely on
          that audit going forward.
          <strong>As of 2026-09-19 the table is empty outright</strong>
          -- its last 10 rows, stale since 2026-09-10, were purged along
          with <code>quotes</code>
          (whose writer <code>run/stream.py</code>
          retired on 2026-09-15). The pre-purge state is kept at
          <code>data/backups/pre_purge_2026-09-19.db</code>.
        </li>
        <li>
          <strong>No longer on this list, as of 2026-09-15:</strong>
          the whole <code>transactions</code>
          table used to sit here as "not written, but not a real gap
          either" (<code>pp_account.py</code>'s
          own daily ledger walk backfilled
          it regardless). It's a real, full port now --
          <code>BoardLive.Relay.Store.record_transactions/3</code>
          writes it live, the same column list and upsert semantics as
          <code>accountstore.record_transactions/2</code>
          -- see the
          Performance section below for why (the month-by-month
          deposits/withdrawals view needed it) and exactly what changed.
        </li>
      </ul>
      <p>
        Every INSERT that IS written uses the exact same column list and <code>ON CONFLICT</code>
        semantics as its Python counterpart
        (<code>boardstore.upsert/3</code>, <code>accountstore.record_account/1</code>, <code>accountstore.record_entries/2</code>) -- not a simplified SQL
        shape, only a subset of the VALUES supplied -- so a row this
        writes is bit-for-bit compatible with one Python would have
        written, and safe to interleave with Python's own writes to the
        same tables. Verified against a real write-then-read-back, not
        just asserted: <code>BoardLive.Relay.Store</code>'s
        own tests include writing a Python-shaped row with real <code>player_id</code>/<code>payout_ladder</code>
        values, then upserting
        over it from Elixir, then confirming those values survived.
      </p>
      <p>
        <strong>Cut over 2026-09-14: BoardLive.Relay now listens on the
        real port, 8788.</strong>
        This was a deliberate, explicitly-confirmed decision, not a
        default this Docs tab made for you -- the subset above means
        every entry captured from here on settles with <code>payout_ladder</code>/<code>pick_protection</code>/<code>promo_tag</code>
        permanently nil (Python's bridge no longer running to fill them
        in), and every board row's <code>player_id</code>/<code>game_id</code>
        stays nil forever rather than the gap closing once identity.py
        exists. Those are real, accepted regressions against the
        full-fidelity Python writes this replaces. The mechanics were one
        config change, exactly as planned: <code>:board_live, :relay_port</code>
        default flipped from 8791 to 8788, <code>prediction/pickem_bridge.py</code>'s
        <code>algo - bridge</code>
        scheduled task ended and disabled so it can't relaunch and fight
        Bandit for the port, and relay.js/hook.js needed zero changes --
        they always dialed <code>ws://127.0.0.1:8788</code>, they just
        now reach a different process on the other end. <code>prediction/pickem_ui.py</code>
        (since retired, 2026-09-16)
        and <code>pp_account.py</code>
        were unaffected: both are file-based
        against paths (<code>data/pickem_slips/slip_latest.json</code>, <code>data/board.db</code>) BoardLive.Relay writes at the identical
        location, not a direct dependency on pickem_bridge.py's process.
      </p>

      <h2 class="text-lg font-semibold">What stays Python, on purpose</h2>
      <ul class="list-disc pl-5">
        <li>
          The scheduled PrizePicks board scrape and <code>pp_account.py</code>
          --
          both go through a headed, DataDome-fingerprinted Chrome profile, which
          the Elixir ecosystem has no equivalent for <em>as currently built</em>
          -- the DataDome bypass itself (a real
          headed Chrome, specific launch flags, a trusted persistent
          profile) is a BROWSER-level trick, not a Python-level one, so it
          is not flatly impossible in Elixir (Wallaby, or driving Chrome
          DevTools Protocol directly). Not attempted here: <code>.browser_profile/</code>
          took real usage to earn trust with DataDome,
          and a subtly different port could poison it with no quick way
          back -- a live, working, hard-to-rebuild asset not worth risking
          on an unverified first attempt.
        </li>
        <li>
          <code>shared/identity.py</code>, the <code>entries</code>/<code>entry_legs</code>
          columns accountstore.py's real settlement math depends on -- see
          BoardLive.Relay above. (The <code>transactions</code>
          table used
          to be listed here too; it's a real Elixir port now, not a
          Python-only one -- same section.)
        </li>
        <li>
          <code>run/agent_daemon.py</code>: it runs Claude against this repo,
          gates on the Python test suite, commits and pushes when you tap
          Auto-fix on a watchdog alert. Nothing in this app talks to it.
        </li>
        <li>
          <code>coverage_audit.py</code> isn't a data pipeline stage at all -- it
          patches this repo's own Python mapping config, gates the change on
          the Python test suite, commits, and pushes. There's nothing to move.
        </li>

        <li>
          Historical backtesting and ML, as originally planned -- <code>research/</code>
          at the repo root is a placeholder for it
          (see its README for why that's a new folder and not <code>batch_pickem/</code>
          or this Elixir app): needs a full
          season of game logs, ML tooling, and iteration speed a compiled
          BEAM app isn't the right tool for. Nothing lives there yet.
        </li>
      </ul>

      <h2 class="text-lg font-semibold">Repo organization</h2>

      <p>
        <code>lib/board_live/</code>
        is grouped by concern rather than one flat 16-module directory: <code>streaming/</code>
        (Ticker, Replay, ParlayProtocol, ParlaySocket, ParlaySupervisor --
        getting quotes in), <code>matching/</code>
        (Board, Matcher, Devig, MarketMap, Names -- joining a quote to the
        PrizePicks board), <code>recommendations/</code>
        (Correlation, ParlayBuilder, Payouts -- what to do with a match), <code>lake/</code>
        (Archive, History, Compactor, Monitor, Purge -- the data lake, both
        writing and reading it), and <code>analytics/</code>
        (Performance -- reading Python's board.db). Module names are
        unchanged (still <code>BoardLive.Matcher</code>, not <code>BoardLive.Matching.Matcher</code>) -- this is a file-layout
        change for readability, not a renaming that would have touched
        every call site and test for no functional gain. <code>test/board_live/</code>
        mirrors the same grouping.
      </p>

      <p>
        At the repo root: <code>batch_pickem/</code>
        is untouched and still the working daily-pick pipeline, kept
        exactly as a fallback; <code>research/</code>
        is new and empty on purpose (see above); everything else
        (<code>run/</code>, <code>shared/</code>, <code>prediction/</code>)
        is unchanged Python that this migration was never going to reach --
        DataDome-bound scraping, account/bet execution, and <code>coverage_audit.py</code>'s
        self-patching job, all covered above under "what stays Python."
      </p>
    </div>
    """
  end
end
