> **Historical.** This describes the Python pick'em UI (`prediction/pickem_ui.py`), retired 2026-09-16. The only UI now is phx/board_live; see its Docs tab. Kept because code comments cite it.

# The live UI: how it works

How a PrizePicks slip on screen becomes a priced verdict, using the streaming
book feed instead of paid polling.

Neither half is started by hand any more. The monitor is a scheduled task
(`.\install_tasks.ps1`); the capture side is a Windows **service**
(`.\deploy\board_live_service.ps1`, elevated). Both come back on their own.
To run one in a terminal instead — to watch its log, or while changing it —
stop the service first (`Stop-Service board_live_board_live`) so it isn't
holding the ports:

```
cd phx/board_live && mix phx.server        # capture,  port 8788 (BoardLive.Relay)
python -m prediction.pickem_ui             # monitor,  port 8789
```

then open <http://127.0.0.1:8789>. **Run the UI from the repo root** — starting
it from another directory is what produced a misleading "no ParlayAPI key"
error, since the config path is resolved relative to the module, not the CWD.

> **`mix phx.server` by hand used to be the ONLY way this started, and that
> cost ten hours of the live feed on 2026-09-15.** The box rebooted at 09:31,
> nobody logged in until 19:14, and nothing restarted the capture side —
> `data/events/date=2026-09-15` has the hole to prove it, and ticks are not
> backfillable.
>
> It now runs as a Windows service under **erlsrv**, Erlang's own service
> wrapper, from a `MIX_ENV=prod` release. That means boot start with nobody
> logged in, and restart-on-failure from the Service Control Manager rather
> than from a human. OTP was never the gap here — `BoardLive.Supervisor`
> restarts ParlaySocket, Archive and the Matcher perfectly well — but no
> runtime can restart itself once the OS has killed it, and that layer simply
> did not exist.
>
> Rebuild and reinstall after changing code: `.\deploy\board_live_service.ps1`
> (elevated). It builds assets, cuts the release, reinstalls the service and
> verifies both ports before returning.
>
> Two things the service does differently from a terminal run: it takes
> `PARLAY_API_KEY` and `SECRET_KEY_BASE` from the service definition rather
> than your user environment (a service does not get your profile's variables —
> installed naively it would run happily and never connect to ParlayAPI), and
> controlling it needs elevation, unlike a scheduled task.
>
> **Four layers protect this, each blind to the next:**
>
> 1. `BoardLive.Supervisor` restarts a crashed child — but dies with its VM.
> 2. The Windows service restarts a dead VM — but cannot see one that is alive
>    and producing nothing.
> 3. `run/pulse.py` polls `/api/health` every 5 minutes and catches exactly
>    that — it exists only to notice an absence the app cannot report itself.
> 4. `BoardLive.Health` pings an external dead man's switch every 60s, which
>    alerts when the pings **stop**. The only signal that survives losing power.
>
> Layer 4 is pinged **from Elixir, not from Python**, deliberately: a pinger
> living in a separate script would keep reporting "alive" while board_live was
> dead. The ping has to stop when the app stops.
>
> Detection used to take two hours, because the check read the archive's file
> mtime and matched rows are slate-driven — a thin evening legitimately
> produces none. `/api/health` reports per-sport `last_frame_age_ms` instead,
> and frames are heartbeat-driven (the upstream sends one every 30s regardless,
> which is why `@silence_timeout_ms` is 75s). Two-hour maybe → sub-minute
> certainty. The archive check remains as an independent second opinion.
>
> To arm layer 4: set `DEADMAN_URL` in the **User environment**, then re-run
> `.\deploy\board_live_service.ps1` (elevated) so it is passed to the service.
> `/api/health` reports `deadman_configured` so an unarmed switch can't be
> mistaken for a quiet one. `shared/alertstate.py` suppresses repeat pushes and
> sends one "resolved" message when a finding clears, which is what makes a
> 5-minute cadence survivable at all.

**Capture moved to Elixir 2026-09-15.** `prediction/pickem_bridge.py` (the
WebSocket server the extension used to dial into) is retired; `BoardLive.Relay`
(phx/board_live) listens on the same `ws://127.0.0.1:8788` now, and
`prediction/pickem_extension`'s hook.js/relay.js needed zero changes to keep
working. See phx/board_live's Docs tab ("BoardLive.Relay" section) for exactly
what's a faithful port versus a disclosed, accepted gap (notably: it does not
capture `entry_legs`, which the old bridge did).

## Reaching it from a phone

```
python -m prediction.pickem_ui --host 0.0.0.0
```

The console prints a QR code; scanning it pairs the phone. **Binding anything
but loopback turns token auth on automatically** — the UI shows open positions
and computed edges, and `/api/refresh_all` spends credits, so an unauthenticated
LAN bind hands both to anything on the network, guest wifi included.

The token rides in the URL the QR encodes, is swapped for a cookie on first
contact and redirected away, so it does not linger in history or autocomplete.
It persists in `data/.ui_token`, so a restart does not mean re-scanning;
`--rotate-token` invalidates every paired device. `--no-auth` exists and says
what it costs.

The relay on 8788 stays on loopback: the extension runs on this machine, so it
never needs to be exposed.

This is one bearer token over plain HTTP. It stops a housemate, a guest and a
port scan. For access from outside the LAN use Tailscale rather than forwarding
a port.

---

## Four moving parts

```
  Chrome (PrizePicks tab)                    ParlayAPI
   |-- hook.js    MAIN world                  wss://.../v1/ws/odds/{sport}
   |     wraps fetch/XHR/WebSocket                    |
   |     sees /projections + placed entries           |
   `-- dom.js     ISOLATED world                      |
         reads the slip off the screen                |
              |                                       |
              v ws://127.0.0.1:8788                   |
         BoardLive.Relay (Elixir)                     |
           writes slip_latest.json                    |
           writes board.db (board+account+entries)    |
              |                                       |
              v (file)                                v (in-process thread)
         pickem_ui.py  :8789 ---------------- parlay_ws.py producer
           worker reprices every 3s            -> in-memory quote store
           browser polls /api/slip every 1s
```

(`board.db` replaced the old `board_live.jsonl` the bridge used to also
write -- `prediction/pickem_slip.py`'s `_use_store()` already preferred the
SQLite store over that file whenever it had rows, well before the capture
side moved to Elixir, so pricing was never actually depending on the file
that stopped being written.)

---

## What each piece does

### `hook.js` — the network hook (MAIN world)

Runs in the page's own JavaScript context, because an isolated content script
gets its own separate globals and cannot see the page's `fetch` or
`WebSocket` at all. It wraps all four transports (`fetch`, `XMLHttpRequest`,
`WebSocket`, `EventSource`) and forwards what crosses them.

That is how the live board (`api.prizepicks.com/projections`) and your **placed
entries** (`/v1/entries`) get captured.

Read-only toward the page: it delegates to the native implementation first and
wraps its own bookkeeping in try/catch, so if capture throws, your session
carries on. It cannot build or submit an entry.

### `dom.js` — the slip reader (ISOLATED world)

Exists because **an unplaced slip never touches the network**. Measured: 271
HTTP frames from a session with a slip open, and not one carried it. PrizePicks
holds the slip in client state until you submit, so the rendered page is the
only place it exists.

It ships the panel's raw **text**, not a parse. Class names are generated and
change per release; the words on screen do not. Python does the parsing, where
a mistake is a re-read of stored text rather than another browser round trip.

It runs in the ISOLATED world, replaces none of the page's globals, and only
queries — it never sets a property, dispatches an event, or clicks. Findings
reach the relay through an isolated-world global rather than `postMessage`,
which crosses worlds and would broadcast everything read off the page straight
back into it.

### `BoardLive.Relay` — capture (port 8788)

The extension dials in (a browser cannot accept inbound connections). Was
`prediction/pickem_bridge.py` until 2026-09-15; now `phx/board_live`'s
`BoardLive.Relay`, listening on the identical address, receiving the
identical frame shapes. It:

* writes `data/pickem_slips/slip_latest.json` — the slip currently on screen
* writes `data/board.db`'s `board`/`account_snapshots`/`entries` tables --
  the live board and account state, flattened from the `/projections` and
  `/users/current`/`/v1/entries` calls the page makes anyway. This is how a
  leg added *after* the 17:00 scrape still resolves.
* appends raw frames for schema work, with bulk payloads stubbed out and a
  64MB per-run budget (an earlier unbounded version filled the disk)

**Not carried over, and this one does NOT self-heal:** `entry_legs` (needs
the same JSON:API `included` resolution the old bridge did for placed-entry
legs) goes permanently empty for any entry captured from 2026-09-15 on.
Nothing else fills it in -- `pp_account.py`'s own daily batch explicitly
can't (`_entries_pages` returns only `data`, not `included`; the bridge was
the only path that ever saw legs), and `shared/payoutaudit.py` reads
`entry_legs` for its same-team-aware payout audit, so that audit's coverage
quietly stops growing past this date.

Two other gaps look similar but are NOT permanent -- both self-heal within
about a day through mechanisms that have nothing to do with the bridge or
relay: `player_id`/`game_id` via the next scheduled board scrape
(re-resolves identity, re-upserts), and `transactions` via `pp_account.py`'s
own daily `backfill_transactions()` ledger walk, which independently calls
`accountstore.record_transactions()` regardless of what captured the
account live -- `shared/behavior.py` and `shared/perfstats.py`, both real
readers of `transactions`, just see data up to a day later than they would
have with the bridge's real-time capture, not a loss. See phx/board_live's
Docs tab for the complete, disclosed list.

### `pickem_ui.py` — pricing and display (port 8789)

Runs the **ParlayAPI websocket inside its own process**, on a background thread
with its own event loop, keeping the newest quote per
`(player, market, line, book)` in memory. Streams start on demand for whatever
leagues the slip needs, and warm the *base* sport — so swapping a WNBA1H leg
for a full-game WNBA one is priced off a connection already open.

---

## The loop that makes it feel live

* A worker thread watches `slip_latest.json` **and** re-prices every 3 seconds
  while streaming. Watching the file alone was right for a static snapshot and
  wrong for a stream: prices move under an unchanged slip, so it would show the
  first quote it ever saw and then freeze — worse than a snapshot, because it
  *looks* live.
* The browser polls `/api/slip` once a second and re-renders.
* Net effect: change a leg on PrizePicks and the verdict updates in about two
  seconds, for zero credits. Verified end to end.

---

## Design decisions worth knowing

### Snapshot + deltas

The websocket's `initial_state` carries only the **last 500 props** for a sport
(measured: exactly 500), and after that only prices that *change* are pushed.
A line sitting still therefore never arrives — which is why a DraftKings line
was visible in the app while absent from the stream.

Each sport is seeded once from a REST pull (3 credits per book) and the stream
keeps it current for free thereafter.

### Live quotes never silently fall back

If the stream cannot price a leg, `_price_live` returns `None` and the caller
decides. A 355-minute-old snapshot price and a 4-second-old stream price must
never be interchangeable. Every priced leg carries a note saying which source
it came from.

### Bounds instead of silence

In play, PrizePicks moves its line faster than the books move theirs, so there
is often no book at the exact line. The ladder still **constrains** the answer:
`P(over L)` falls as `L` rises, so a rung either side pins it between two
prices, and rungs on one side give a one-sided constraint.

That is a bound, not an interpolation — no point estimate is invented. The EV
becomes a range and the verdict only commits when both ends agree, otherwise
`UNCLEAR`.

### Flat payout, not brand

What disqualifies a source is a **flat payout**, not its name. PrizePicks pays
a fixed multiplier whatever the line, so quoting it back at itself is circular.
A two-sided American price is a priced market, whoever carries it.

Measured on the live feed: Underdog sends 42 two-sided rows with 154 distinct
over-prices (its *sportsbook* product), while Betr sends 70 rows and not one
two-sided. So only the pick'em products being bet into are excluded by name;
everything else must simply produce a two-sided quote.

### Period props are refused outright

PrizePicks posts leagues like `WNBA1H` and `WNBA1Q`. Books quote the **full
game**, so a 17.0 first-half Pts+Rebs+Asts line against the full-game market is
a different event worth roughly double the production — mapping it would show a
large edge that does not exist.

The same player and stat can appear under several leagues at once (Caitlin
Clark has PRA under both WNBA1H at 16.5–22.5 and WNBA at 29.5–56.5), so **the
line is part of the identity** when resolving which league a leg belongs to.

---

## Diagnostics

| Endpoint | Cost | What it answers |
|---|---|---|
| `/api/slip` | free | the current slip, priced |
| `/api/live` | free | what the stream is actually quoting |
| `/api/why?player=&stat=&line=` | free | where the pricing path stopped |
| `/api/preflight` | free | can a paid refresh run, and what would it cost |
| `/api/refresh_all` | **9 credits** | POST only; fresh per-book prices |

`/api/why` exists because "no price" used to collapse five distinct causes into
one message: no league resolved, no market mapping, an empty store, a line no
rung can price, or nothing devigable. From outside the process they were
indistinguishable — which is the difference between "the code is broken" and
"no book is quoting this player".

---

## The operating window

This only works between the two ends of the day:

| | |
|---|---|
| **Too early** (>14h out) | books have not posted — one measured pull kept 22 of 6,827 rows |
| **The window** | from when books post in the morning until first pitch |
| **Too late** (in play) | book rows get dropped, Kalshi closes, PrizePicks settles |

Most apparent failures during development were one source or another correctly
having nothing, with the code blaming coverage instead of the clock.

---

## Known limits

* **bet365's MLB response truncates at 5,000 rows**, so book coverage is
  incomplete on large slates. The warning is printed during a match.
* **CFB coverage rests entirely on bet365.** Measured 2026-09-01 across all
  three books: bet365 returns 503 two-sided NCAAF rows, while DraftKings
  returns 2,041 and Fanatics 130 — all of them milestone/anytime markets
  ("25+ receiving yards", "anytime TD"), which are one-sided and cannot be
  devigged. So if bet365 is down or truncates, CFB has no reference at all.
  (This entry previously said CFB and NFL had no coverage; that was true of the
  old Odds API path, not the ParlayAPI feed.)
* **Most of the board cannot be priced, and that is a book limitation.** Of
  45,858 scraped rows only ~46% map to a two-sided market. Tennis (4,400 rows),
  EPL (2,448), KBO, NPB and the esports leagues return *zero* two-sided props
  from any of the three books — see `NO_BOOK_REFERENCE` in
  `batch_pickem/league_markets.py`, which records the probe so it is not
  repeated. Those leagues are scraped and stored, never priced.
* **In-play quote age is the number that matters.** On one measured MLB pull
  the median book quote was 20 minutes old with only 4% fresher than two
  minutes. The age column is colour-coded: green under 2 min, red past 10.
* **Chrome needs disk headroom.** Below roughly 1GB free the board scrape dies
  with `AllocateRingBuffer() failed`, which looks like a bot-check failure and
  is not.
