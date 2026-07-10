# Algo Sports Betting — PrizePicks Scanner

Pipeline: **scrape PrizePicks board** → **match lines to sharp sportsbook props → devig** →
score legs → optimize full entries (correlation-aware).

Current status:
- Stage 1 (scraper) — **working**
- Stage 2 (sportsbook matcher + devig) — **working, offline-validated; needs an Odds API key to run live**
- Stage 3 (entry optimizer) — **working, offline-validated**
- Stage 4 (demon/goblin distribution model) — **model + playing-time adjustment
  built and validated (bias eliminated). Prices the whole board accurately, but
  cannot yet produce demon/goblin BETS: that needs PrizePicks' demon/goblin
  payout + direction mechanics, which are not modeled (see below).**

## Stage 2: sportsbook matcher

Attaches each PrizePicks line a **no-vig consensus probability** from sharp
sportsbooks (via The Odds API) — the sharp signal the entry optimizer turns
into EV. Modules:

- `scanner/devig.py` — American-odds math + vig removal (multiplicative / additive / power)
- `scanner/oddsapi.py` — The Odds API v4 client (per-event player props; surfaces quota)
- `scanner/mlb_markets.py` — PrizePicks stat → Odds API market map (unmapped stats skipped)
- `scanner/names.py` — player-name normalization + fuzzy match across sources
- `scanner/match.py` — joins board ↔ book props, devigs at the matched line

Each module self-tests offline:
```powershell
.\.venv\Scripts\python -m scanner.devig
.\.venv\Scripts\python -m scanner.names
```

### Going live (needs an Odds API key)

1. Get a free key at https://the-odds-api.com/ (free tier = 500 requests/month).
2. Copy `config.local.example.json` → `config.local.json` and paste your key
   (or set the `ODDS_API_KEY` env var). `config.local.json` is gitignored.
3. Run the matcher (first scrape the board so `data/board_latest.jsonl` exists):
   ```powershell
   .\.venv\Scripts\python -m scanner.scrape --leagues MLB
   .\.venv\Scripts\python -m scanner.match
   ```
   Output: `data/matched_latest.jsonl` — one row per matched prop with
   `fair_prob_over/under`, `book_line`, `line_match`, `n_books`, and the
   PrizePicks `tier`/`is_discounted` flags.

**Quota note:** each event's props cost quota = (#markets) × (#regions). With
~13 MLB markets that's ~13 units per game; the client prints remaining quota so
you can watch it. Limit games with `run(limit_events=N)` while testing.

## Stage 3: entry optimizer

Turns matched props into the **exact slip(s) to place** — legs, entry type,
and stake — not orphaned "good legs." Modules:

- `scanner/payouts.py` — PrizePicks Power/Flex multiplier tables. **Verify these
  against your own account** (they vary by region/promo); they drive every EV.
- `scanner/ev.py` — entry EV via exact Poisson-binomial hit distribution, plus
  fractional-Kelly stake sizing (numeric, handles Flex's multi-outcome payoff).
- `scanner/optimize.py` — searches legal leg combinations (distinct players,
  2+ teams), values each, ranks by EV, returns diversified slips or "NO PLAY".

Each self-tests offline:
```powershell
.\.venv\Scripts\python -m scanner.payouts   # (no output = imports clean)
.\.venv\Scripts\python -m scanner.ev
```

Run it (after a live matcher run has produced `data/matched_latest.jsonl`):
```powershell
.\.venv\Scripts\python -m scanner.optimize
```
Output: ranked entries with EV, win probability, and a **quarter-Kelly stake %
of bankroll**, saved to `data/recommendations_latest.jsonl`. You place manually.

### v1 limitations (deliberate, documented)

- **Standard tier only.** Demon/goblin lines differ from every book line, so
  their true probability needs a full stat *distribution*, not a single
  devigged book number. Including them now would fabricate EV. (Next refinement.)
- **Independence assumption.** EV assumes legs are independent. Same-team stacks
  are *flagged* (`corr_flag`) because real positive correlation makes their true
  EV higher than shown — a correlation model (needs historical data) is the
  other major next step.
- **Ranking is by EV.** A high-EV 6-leg longshot can rank above a steadier play;
  weight the **stake %** column, which already shrinks high-variance entries.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\playwright install chromium   # Chrome must also be installed
```

## Usage

```powershell
.\.venv\Scripts\python -m scanner.scrape                # full board
.\.venv\Scripts\python -m scanner.scrape --leagues NBA MLB
```

Output:
- `data/raw/pp_board_<timestamp>.json` — raw API snapshots (keep for backtesting)
- `data/board_latest.csv` / `.jsonl` — normalized rows: player, stat, line,
  tier (standard/demon/goblin), promo/discount flags

## Stage 4: distribution model + playing-time adjustment

Prices the 90% of the board (demon/goblin) that no sportsbook quotes, using the
free MLB Stats API — no key. Modules:

- `scanner/mlb_stats.py` — player directory + per-game stat series (cached).
- `scanner/distribution.py` — negbin/Poisson fit → P(over/under any line), plus
  `adjusted_line_probability` (playing-time-scaled).
- `scanner/lineups.py` — today's confirmed lineups (batting slot → expected PAs)
  and probable pitchers.
- `scanner/price_tiers.py` — prices every confirmed prop, all tiers, with a
  book cross-check where a sportsbook priced the same line.

Run: `python -m scanner.price_tiers` → `data/priced_legs_latest.jsonl`.

**Validated:** against the sharp book on 55 confirmed-lineup hitters, the
playing-time adjustment cut signed bias from −3.1% to **+0.4%** (eliminated) and
mean abs error to ~4% (matchup noise). The model now agrees with sharp books
where both exist — which is exactly why it finds **no** standard-tier edge
(PrizePicks standard lines *are* the market).

**Two walls before demon/goblin BETS are possible:**
1. **Payout + direction mechanics unmodeled.** Demon/goblin are directional,
   boosted/reduced-payout lines. Naively picking the higher-probability side
   yields nonsense (trivially-true unders like "under 0.5 triples @ 99%"). We
   need PrizePicks' current demon/goblin payout structure and offered direction
   — verify against a live account (the 1.05/1.0/0.95 tier weights suggest a
   points-based flex, which would also change Stage 3's payout tables).
2. **Model-only "edges" are suspect.** A model-only standard leg reading 66%
   is more likely model overreach than a soft line, precisely because standard
   lines are sharp. Trust `book_confirmed` legs; treat `model_only` as a
   research signal, not a bet.

## League coverage (auto-activating)

Section 1 (vs sharps) covers every league in `league_markets.LEAGUES`:
MLB, WNBA, WORLD CUP (Over-only markets use a flagged vig-haircut estimate,
not a true devig), plus **NFL, NBA, NHL configured dormant** — they activate
automatically when their seasons start (board rows + upcoming events appear).
Only games within 36h are probed (books don't post props earlier).

Section 2 (fair-line correlation) runs one provider per sport
(`corr_providers.PROVIDERS`): MLB (game logs + lineups), WNBA
(stats.wnba.com), TENNIS (Sackmann CSVs, pooled opponent lifts), Dota2
(OpenDota per-map kills, line/2 approximation), LoL (Leaguepedia cargo API,
2.5s pacing + 30s rate-limit backoff; Bo3 lines at line/2.4), and CS2 (stub:
no free per-map kills source exists -- HLTV blocks scraping, bo3.gg's API
lacks player game stats; reports its own unavailability). Providers fail
soft; adding a sport = one class implementing `top_pairs()`.

**Key measured fact:** Dota2 same-team kills lifts run 1.44–1.73x — the only
sport found ABOVE the 1.33x threshold where correlation alone beats standard
multipliers on fairly-priced lines.

## Daily job

`python -m scanner.daily` (add `--no-scrape` to reuse existing data) produces a
three-section report saved to `data/reports/daily_<date>.txt`:

1. **Edges + correlation rundown** — same-game pairs, team stacks, cross-game
   mispricing with EV and breakeven multipliers (compare vs app display).
2. **Fair-line correlation picks** — props with no sharp reference, legs assumed
   50%; ranked purely by measured same-team lift. +EV at 3x needs lift > 1.33.
3. **Promo/goblin lineups** — flash-sale lines built into highest-EV entries.
   Goblin hit probabilities are implied from observed payout ratios
   (2-pick w/ goblin = 2x ⇒ p≈0.75; 3-pick w/ one goblin = 3.5x ⇒ p≈0.714).

## Why the scraper opens a Chrome window

PrizePicks' projections API is behind DataDome bot protection. Findings from
testing (July 2026):

- Plain HTTP and TLS-impersonated clients (curl_cffi): **403**.
- Headless browsers (any flavor, even with valid cookies): **captcha**.
- The DataDome cookie is bound to the browser's TLS fingerprint — it cannot
  be replayed from a lightweight HTTP client.
- A **headed real Chrome** with `--disable-blink-features=AutomationControlled`
  and `--enable-automation` removed passes the interstitial automatically.
- Trust lives in `.browser_profile/`. **Never open the trusted profile in
  headless mode** — a captcha'd visit poisons the profile and headed runs
  start getting captchas too. If that happens: delete `.browser_profile/`
  and run again (fresh identity re-earns trust).

No PrizePicks account or login is used anywhere; the board is public.

## Notes

- Scraping violates PrizePicks ToS. No automation touches any user account.
- Keep polling polite (the scraper sleeps between league fetches).
