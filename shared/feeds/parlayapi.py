"""ParlayAPI client -- replaces The Odds API as the sportsbook prop source.

Why the swap: The Odds API bills (#markets x #regions) PER EVENT, so one MLB
slate costs ~195 of the 500 free monthly credits -- about 2.5 slates a month,
which is why daily.py has a once-per-calendar-day quota policy at all. Here a
whole sport costs 3 credits flat, and events/sports listings cost 0.

This module deliberately produces the SAME index shape as
match.index_book_props() -- {(name_key, odds_api_market): [BookLine, ...]} --
so match_board() and everything downstream (optimize, corr_bets, daily) work
unchanged. The swap is a source change, not a pipeline change.

Three things about this feed that are not obvious and will silently corrupt
results if ignored:

 1. The unfiltered board is SAMPLED under a per-source cap (5000-row pages,
    10000-row serving cap) -- per-book counts off an unfiltered pull understate
    coverage. Filtered calls return every row for the filter and are charged
    once, so we always fetch one book at a time.
 2. PrizePicks/Underdog/Sleeper are IN this feed as bookmakers. Including them
    in the fair-probability consensus would devig PrizePicks against itself.
    They are excluded via the feed's own `is_dfs_flat_payout` flag.
 3. Market keys are not The Odds API's, are aliased several ways, and
    `player_strikeouts` mixes pitcher and batter props in one key. See
    normalize_market().

Self-test (live, ~6 credits):
    python -m shared.feeds.parlayapi
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from shared.config import get_parlay_api_key
from shared.names import name_key

BASE = "https://api.parlay-api.com/v1"

# Real sportsbooks worth putting in a consensus, best two-sided coverage first.
# Two-sided rate matters more than brand here: devig_two_way needs BOTH prices,
# and measured on a full MLB board FanDuel quotes both sides on only ~2% of
# prop rows while Parx and Fliff are near 100%. A book that never quotes an
# under contributes nothing but a one-sided haircut estimate.
CONSENSUS_BOOKS = [
    "draftkings", "bet365", "fanatics", "hardrock", "parx",
    "betmgm", "fanduel", "caesars", "bovada", "betrivers", "fliff",
]

# No-vig exchange: its price IS the fair probability, so it needs no devig.
# Kept out of CONSENSUS_BOOKS because devigging an already-no-vig price would
# shave a margin that isn't there. Useful as an independent cross-check.
EXCHANGE_BOOKS = ["novig"]

# ParlayAPI market_key -> the Odds API market key mlb_markets.py already speaks.
# Only unambiguous keys live here; see normalize_market() for the rest.
PARLAY_TO_ODDS_MARKET: dict[str, str] = {
    # Batter
    "player_hits": "batter_hits",
    "player_total_bases": "batter_total_bases",
    "player_home_runs": "batter_home_runs",
    "player_rbis": "batter_rbis",
    "player_runs": "batter_runs_scored",
    "player_singles": "batter_singles",
    "player_doubles": "batter_doubles",
    "player_triples": "batter_triples",
    "player_stolen_bases": "batter_stolen_bases",
    "player_hits_runs_rbis": "batter_hits_runs_rbis",
    "player_hitter_strikeouts": "batter_strikeouts",
    "player_walks": "batter_walks",
    "player_bat_walks": "batter_walks",
    "player_batter_walks": "batter_walks",
    # Pitcher
    "player_pitcher_strikeouts": "pitcher_strikeouts",
    "player_strike_outs": "pitcher_strikeouts",
    "player_outs": "pitcher_outs",
    "player_pitching_outs": "pitcher_outs",
    "player_pitcher_outs": "pitcher_outs",
    "player_hits_allowed": "pitcher_hits_allowed",
    "player_walks_allowed": "pitcher_walks",
    "player_earned_runs": "pitcher_earned_runs",
    "player_earned_runs_allowed": "pitcher_earned_runs",

    # Basketball (WNBA/NBA). Most keys are already the Odds API's; the combo
    # markets are abbreviated here and need expanding.
    "player_points": "player_points",
    "player_rebounds": "player_rebounds",
    "player_assists": "player_assists",
    "player_threes": "player_threes",
    "player_blocks": "player_blocks",
    "player_steals": "player_steals",
    "player_turnovers": "player_turnovers",
    "player_frees_made": "player_frees_made",
    "player_pts_rebs": "player_points_rebounds",
    "player_pts_asts": "player_points_assists",
    "player_pts_rebs_asts": "player_points_rebounds_assists",
    # A third spelling of the same market, seen on the websocket alongside the
    # other two in one 35-second window.
    "player_pra": "player_points_rebounds_assists",
    "player_rebs_asts": "player_rebounds_assists",
    "player_three_pointers": "player_threes",

    # Football (NFL). This feed emits both a short and a long alias for the
    # same market (player_rush_yds AND player_rushing_yards), so both map.
    "player_pass_yds": "player_pass_yds",
    "player_passing_yards": "player_pass_yds",
    "player_rush_yds": "player_rush_yds",
    "player_rushing_yards": "player_rush_yds",
    "player_rec_yds": "player_reception_yds",
    "player_receiving_yards": "player_reception_yds",
    "player_receptions": "player_receptions",
    "player_passing_touchdowns": "player_pass_tds",
    "player_pass_tds": "player_pass_tds",
    "player_pass_attempts": "player_pass_attempts",
    "player_pass_completions": "player_pass_completions",
    "player_pass_interceptions": "player_pass_interceptions",
    "player_rush_attempts": "player_rush_attempts",
    "player_rush_reception_yds": "player_rush_reception_yds",
    "player_kicking_points": "player_kicking_points",
    "player_sacks": "player_sacks",

    # Hockey (NHL) and soccer. player_points/player_assists are shared with
    # basketball above and map identically, so they need no second entry.
    "player_shots_on_goal": "player_shots_on_goal",
    "player_goals": "player_goals",
    "player_blocked_shots": "player_blocked_shots",
    "player_total_saves": "player_total_saves",
    # NHL's saves market is spelled player_saves by every book that quotes it
    # (2026-10-15: bovada, fliff, novig, pinnacle, sleeper, underdog), and the
    # canonical player_total_saves is quoted by none -- so "goalie saves" read
    # MAPPED in coverage and priced nothing (133 board rows). Written now
    # because the market is back: on 2026-09-30 it had vanished, and the alias
    # was deferred to "a morning the market is there". Soccer's "goalie saves"
    # is unmapped in league_markets, so its player_saves rows stay unused.
    "player_saves": "player_total_saves",
    "player_shots": "player_shots",
    "player_shots_on_target": "player_shots_on_target",
}

# Deliberately NOT mapped, and why: `*_alt` are alternate-line ladders that
# duplicate the main market at every line, `*_milestones` are one-sided
# "N or more" props that cannot be devigged as a pair, and correct_score /
# winning_margin / race_to_* are game props with no PrizePicks equivalent.
# Leaving them out of the dict is what skips them.

# `player_strikeouts` carries BOTH pitcher and batter strikeout props (observed
# lines 0.5 -> 8.5 in one key). Mapping it wholesale to pitcher_strikeouts would
# price a batter's 0.5 K prop against a pitcher's distribution -- garbage EV, and
# silently so. We split on the line instead: measured on a full board, batter
# strikeout lines top out at 2.5 and pitcher lines start at 3.5, so any
# threshold in between is safe today. Rows in the overlap are DROPPED rather
# than guessed.
# Every name the mapping can produce. A feed row already using one of these is
# correct as-is, not unknown -- see normalize_market. Derived rather than
# hand-listed so it cannot drift out of step with the table above.
_CANONICAL_MARKETS = frozenset(PARLAY_TO_ODDS_MARKET.values()) | {
    "batter_strikeouts", "pitcher_strikeouts",
}

_K_BATTER_MAX = 2.5
_K_PITCHER_MIN = 3.5


def market_map_pairs() -> list[tuple[str, str]]:
    """(raw feed key, canonical) for every static alias PLUS every canonical
    name mapped to itself -- the one place this table exists, so a SQL
    lookup built from it (run.query's DuckDB attach, shared.views'
    market_map) can never hand-copy a stale copy of normalize_market()'s
    static half. The strikeout split is line-dependent and has no static
    answer; callers apply that as a CASE alongside this table, same as
    normalize_market() does in Python.
    """
    return list(PARLAY_TO_ODDS_MARKET.items()) + [(m, m) for m in _CANONICAL_MARKETS]

# The feed occasionally emits un-substituted template text as a player name
# (e.g. "{optionTypeAbbr}{value} Hits"). Those rows cannot be joined to a board.
_JUNK_NAME_MARKERS = ("{", "}")


@dataclass
class Quota:
    remaining: int | None = None

    def __str__(self) -> str:
        return "?" if self.remaining is None else str(self.remaining)


class ParlayClient:
    """Thin ParlayAPI v1 client. Credits: /props = 3, /sports & /events = 0."""

    def __init__(self, api_key: str | None = None, base: str = BASE) -> None:
        self.api_key = api_key or get_parlay_api_key()
        if not self.api_key:
            raise RuntimeError(
                "No ParlayAPI key. Set PARLAY_API_KEY, or add "
                '{"parlay_api_key": "..."} to config.local.json. '
                "Free tier (1000 credits/mo, no card): "
                "https://api.parlay-api.com/signup"
            )
        self.base = base
        self.quota = Quota()

    # RETRY THE ERRORS THAT ASK TO BE RETRIED.
    #
    # On 2026-09-23 the 17:00 batch lost its ENTIRE MLB slate -- 7,525 board
    # rows, plus NBA and NHL -- to this:
    #
    #   bet365: ParlayAPI /sports/baseball_mlb/props -> HTTP 503:
    #     {"error":"props_temporarily_busy",
    #      "detail":"The props board is being rebuilt under load.
    #                Retry in a couple of seconds."}
    #   MLB: no props from bet365, skipping (3 credits spent, 6 saved)
    #
    # run_all_parlay probes one book before committing to a league, so a
    # single transient failure at one instant discards the whole sport for the
    # day. The response literally says to retry; nothing did. Every non-MLB
    # leg in that night's push came from the app rather than the batch, and it
    # read as a disagreement between two systems rather than one going blind.
    #
    # Retried HERE, in the client, so /events, /scores and /odds get it too
    # rather than only the one call that happened to hurt.
    _RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
    _RETRY_ATTEMPTS = 4
    _RETRY_BACKOFF_S = 2.0

    def _get(self, path: str, **params: Any) -> tuple[Any, dict[str, str]]:
        params["apiKey"] = self.api_key
        url = f"{self.base}{path}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"User-Agent": "algo-scanner/1.0"})

        last = None
        for attempt in range(self._RETRY_ATTEMPTS):
            try:
                with urllib.request.urlopen(req, timeout=90) as r:
                    body, headers = r.read(), dict(r.headers)
                break
            except urllib.error.HTTPError as e:
                detail = e.read()[:200].decode("utf-8", "replace")
                last = RuntimeError(f"ParlayAPI {path} -> HTTP {e.code}: {detail}")
                # 4xx is a refusal, not a hiccup: a bad key or an unknown sport
                # will answer the same way however many times it is asked.
                if e.code not in self._RETRY_STATUS:
                    raise last from e
            except TimeoutError as e:
                # A READ TIMEOUT IS NOT A URLError, AND IT COST THE WHOLE BATCH.
                #
                # 2026-10-02 17:00: the board scraped fine and MLB matched 1,875
                # props, then the next league's /props read timed out at 90s and
                # the run died at 17:05:46 with no report, no push and no
                # matched_latest.jsonl. WNBA, NFL, NBA, NHL and CFB were all
                # still to come -- NFL's 7,829 and CFB's 8,165 board rows among
                # them -- so one slow response lost the evening slate.
                #
                # urllib lets the bare socket timeout through. It is an OSError,
                # and so is URLError, but TimeoutError is NOT a subclass of
                # URLError, so the clause below never saw it: zero of the four
                # retries ran for the single most obviously transient failure
                # there is. The 2026-09-23 retry above was written for exactly
                # this class of problem and missed this member of it.
                #
                # Raised as RuntimeError like the others on purpose -- that is
                # what match.run_all_parlay's per-book `except RuntimeError`
                # catches, so a league that stays slow is now demoted to "this
                # league is missing from today's match" instead of killing the
                # process before any report is written.
                last = RuntimeError(f"ParlayAPI {path} timed out: {e}")
            except (http.client.HTTPException, ConnectionError) as e:
                # THE SAME HOLE, ONE CLASS OVER. urlopen wraps errors while
                # connecting in URLError, but r.read() raises whatever the
                # socket does mid-body. 2026-10-21 13:34 poll_board died on a
                # bare `http.client.IncompleteRead(0 bytes read)`: the server
                # closed the connection after the headers, no attempt was
                # retried, and the run log blamed our code. HTTPException
                # (IncompleteRead, RemoteDisconnected) is not an OSError at all;
                # a reset mid-read is a ConnectionError, not a URLError.
                last = RuntimeError(f"ParlayAPI {path} connection dropped: {e!r}")
            except urllib.error.URLError as e:
                last = RuntimeError(f"ParlayAPI {path} unreachable: {e.reason}")

            if attempt == self._RETRY_ATTEMPTS - 1:
                raise last
            # Linear, not exponential: the server says "a couple of seconds",
            # and a props board being rebuilt is measured in seconds rather
            # than minutes. Four tries spans ~12s, well inside the batch's
            # tolerance and far short of a stall.
            time.sleep(self._RETRY_BACKOFF_S * (attempt + 1))

        rem = headers.get("x-requests-remaining")
        if rem and rem.isdigit():
            self.quota.remaining = int(rem)
        return json.loads(body.decode("utf-8", "replace")), headers

    def list_events(self, sport_key: str) -> list[dict]:
        """Upcoming events. Costs 0 credits."""
        data, _ = self._get(f"/sports/{sport_key}/events")
        return data if isinstance(data, list) else []

    def scores(self, sport_key: str) -> list[dict]:
        """Recent and in-progress events with TEAM scores. Costs 0 credits.

        Carries `completed`, which `/events` does not -- that flag is the only
        thing here that can mark a game final.

        THESE ARE TEAM SCORES, NOT BOX SCORES. There are no player stats in
        this payload, so it cannot settle a player prop: `outcomes` still needs
        a per-league box-score feed. It is a schedule source, not a grading
        one. See run/sync_games.py.
        """
        data, _ = self._get(f"/sports/{sport_key}/scores")
        return data if isinstance(data, list) else []

    def prop_markets(self, sport_key: str) -> list[dict]:
        """Every prop market key this sport offers, with its books. 0 credits.

        The authority on the feed's OWN market spellings, which is what
        /props' `markets` parameter matches against. run/coverage_audit.py has
        read this endpoint since it was written; props() needs it too, so it
        lives on the client rather than being opened a second time.
        """
        data, _ = self._get(f"/sports/{sport_key}/props/markets")
        rows = data if isinstance(data, list) else (data.get("data") or [])
        return [r for r in rows if isinstance(r, dict)]

    def props(self, sport_key: str, bookmaker: str,
              markets: list[str] | None = None) -> list[dict]:
        """Every prop row for ONE book. 3 credits per call, whatever the params.

        Always single-book: an unfiltered board is sampled under the per-source
        cap, and a sampled board silently understates a book's coverage.

        PASS `markets`, AND PASS FEED KEYS. An unnarrowed call is capped at
        5,000 rows and the cap does not spend itself on what you need. Measured
        on draftkings/americanfootball_nfl, 2026-10-04:

            unnarrowed:  5,000 rows, truncated, spread over 133 market keys;
                         of the 12 markets NFL actually maps, 4 were present
            narrowed:      905 rows, NOT truncated, all 12 honoured, same
                         3 credits -- and the rows for the markets we do map
                         roughly doubled (receptions 109 -> 202, sacks 11 -> 45)

        So the truncation was not merely "incomplete coverage": the budget was
        being spent on 121 market keys this system does not price, and the four
        highest-volume NFL props were being cut entirely.

        The keys must be the FEED's OWN SPELLINGS, not the canonical names in
        batch_pickem/league_markets.py. The feed quotes player_receiving_yards,
        player_rushing_yards, player_passing_yards and player_passing_touchdowns;
        the maps hold player_reception_yds, player_rush_yds, player_pass_yds and
        player_pass_tds, and normalize_market/2 translates at index time. Asking
        for the canonical names returns a clean, untruncated, confident response
        with those four markets MISSING -- strictly worse than the truncation,
        because nothing warns. batch_pickem.match.feed_markets_for/3 derives the
        right list from the free /props/markets listing; do not hand-roll it.

        A narrowed call that STILL truncates is split in half and retried, which
        costs 3 more credits per split and is rare: 12 markets came back at 905
        rows, a fifth of the cap. Bounded by the list halving to one key, and a
        single market that truncates on its own is reported rather than hidden.
        """
        params: dict[str, Any] = {"bookmakers": bookmaker}
        if markets:
            params["markets"] = ",".join(markets)

        data, headers = self._get(f"/sports/{sport_key}/props", **params)
        rows = data if isinstance(data, list) else []

        if str(headers.get("x-result-truncated", "")).lower() != "true":
            return rows

        # Still truncated. Halve the market list and ask again -- the only
        # remedy the API offers, and the warning below used to be the whole
        # response to this condition.
        if markets and len(markets) > 1:
            half = len(markets) // 2
            return (self.props(sport_key, bookmaker, markets[:half])
                    + self.props(sport_key, bookmaker, markets[half:]))

        scope = f"{len(markets)} market(s)" if markets else "ALL markets"
        print(f"  WARNING: {bookmaker} {sport_key} response TRUNCATED at "
              f"{headers.get('x-result-row-count')} rows ({scope}) -- coverage "
              f"is incomplete and cannot be narrowed further.")
        return rows

    def game_lines(self, sport_key: str, markets: str = "h2h",
                   bookmakers: str | None = None) -> list[dict]:
        """Moneyline / spread / total quotes across every book. 1 credit.

        Far cheaper than /props (3 credits per book) because one call returns
        every bookmaker at once, so polling this through a slate is affordable.

        GOTCHA: passing regions= alongside bookmakers= silently returns ZERO
        events -- no error, just an empty list. Neither is needed here, so
        neither is sent.

        Returns the raw event list; prices are DECIMAL odds.
        """
        params: dict[str, Any] = {"markets": markets}
        if bookmakers:
            params["bookmakers"] = bookmakers
        data, _ = self._get(f"/sports/{sport_key}/odds", **params)
        return data if isinstance(data, list) else []

    def props_multi(self, sport_key: str,
                    books: list[str] | None = None) -> list[dict]:
        """Prop rows across the consensus books. 3 credits PER BOOK.

        A book with no rows for this sport is skipped silently -- dormant
        leagues and regional books legitimately return nothing.
        """
        out: list[dict] = []
        for b in (books if books is not None else CONSENSUS_BOOKS):
            try:
                rows = self.props(sport_key, b)
            except RuntimeError as e:
                print(f"  {b}: {e}")
                continue
            if rows:
                out.extend(rows)
        return out


def h2h_quotes(event: dict) -> tuple[str, str, dict[str, tuple[float, float]]]:
    """One /odds event -> (team_a, team_b, {book: (dec_a, dec_b)}).

    Shaped for research.fairvalue.consensus(). Books quoting only one side are
    dropped: a one-sided price cannot be devigged, only guessed at, and a guess
    in a consensus is worse than an absence.
    """
    home = event.get("home_team") or ""
    away = event.get("away_team") or ""
    out: dict[str, tuple[float, float]] = {}
    for bm in event.get("bookmakers") or []:
        key = bm.get("key")
        if not key:
            continue
        for mk in bm.get("markets") or []:
            if mk.get("key") != "h2h":
                continue
            prices = {o.get("name"): o.get("price")
                      for o in (mk.get("outcomes") or [])}
            a, b = prices.get(away), prices.get(home)
            if a and b:
                try:
                    out[key] = (float(a), float(b))
                except (TypeError, ValueError):
                    pass
    return away, home, out


def normalize_market(market_key: str, line: float | None) -> str | None:
    """ParlayAPI market_key -> Odds API market key, or None to skip.

    The line is needed because `player_strikeouts` is not one market: it mixes
    pitcher and batter strikeout props. See _K_BATTER_MAX / _K_PITCHER_MIN.
    """
    if market_key == "player_strikeouts":
        if line is None:
            return None
        if line <= _K_BATTER_MAX:
            return "batter_strikeouts"
        if line >= _K_PITCHER_MIN:
            return "pitcher_strikeouts"
        return None  # ambiguous overlap -- refuse to guess
    mapped = PARLAY_TO_ODDS_MARKET.get(market_key)
    if mapped:
        return mapped
    # The feed emits several spellings for one market -- WNBA points+rebounds+
    # assists arrives as player_pts_rebs_asts, player_points_rebounds_assists
    # AND player_pra in the same 35-second window. Only the first was mapped,
    # so rows already carrying the CANONICAL name were dropped as unknown.
    # Anything that is already a target name passes through unchanged.
    if market_key in _CANONICAL_MARKETS:
        return market_key
    return None


# DFS pick'em apps, by name -- the backstop for the flag below. REST rows carry
# `is_dfs_flat_payout` (true on every underdog and sleeper row, checked
# 2026-10-15); the WEBSOCKET rows carry no such field, which is how
# BoardLive's consensus came to include them (13-58% of line_moves per day).
# BoardLive.ParlayProtocol holds the same list; keep the two equal.
DFS_BOOKS = frozenset({"prizepicks", "underdog", "sleeper", "pick6", "betr",
                       "dabble"})


def _usable(row: dict) -> bool:
    """Rows that can contribute a fair probability to the consensus."""
    if row.get("is_dfs_flat_payout"):
        return False  # PrizePicks/Underdog/Sleeper: circular, not a reference
    if str(row.get("bookmaker") or "").lower() in DFS_BOOKS:
        return False  # same, when a row arrives without the flag
    player = row.get("player") or ""
    if not player or any(m in player for m in _JUNK_NAME_MARKERS):
        return False
    return row.get("line") is not None


def index_props(rows: list[dict], skip_started: bool = True) -> dict[tuple[str, str], list]:
    """Flat ParlayAPI rows -> match.index_book_props()'s index shape.

    Returns {(name_key(player), odds_api_market): [BookLine, ...]} so that
    match.match_board() consumes this with no changes.

    skip_started drops props for games already underway. Unlike the Odds API
    path -- where started games simply return nothing, so the filter was
    implicit -- this feed keeps serving rows for live games (14 of 45 MLB
    events on one evening pull). Those prices cannot be bet and would pollute
    the consensus, so they go.
    """
    import datetime as _dt

    from shared.quotes import BookLine  # local: avoid a circular import

    now = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    index: dict[tuple[str, str], list] = defaultdict(list)
    dropped_started = 0
    for r in rows:
        if not _usable(r):
            continue
        if skip_started and (r.get("commence_time") or "") <= now:
            dropped_started += 1
            continue
        line = float(r["line"])
        market = normalize_market(r.get("market_key") or "", line)
        if not market:
            continue
        player = r["player"]
        index[(name_key(player), market)].append(
            BookLine(
                book=r.get("bookmaker", "?"),
                player=player,
                market=market,
                point=line,
                over_american=r.get("over_price"),
                under_american=r.get("under_price"),
                age_s=r.get("age_seconds"),
            )
        )
    if dropped_started:
        print(f"  dropped {dropped_started} rows for games already underway")
    return index


def fetch_index(sport_key: str, books: list[str] | None = None,
                client: ParlayClient | None = None) -> dict[tuple[str, str], list]:
    """One call: fetch consensus books for a sport and return a match-ready index."""
    client = client or ParlayClient()
    rows = client.props_multi(sport_key, books)
    return index_props(rows)


def _self_test() -> None:
    """Live smoke test: does the mapping actually cover the board? (~6 credits)"""
    from collections import Counter

    c = ParlayClient()
    print(f"ParlayAPI self-test -- credits before: {c.quota}")
    rows = c.props_multi("baseball_mlb", ["draftkings", "bet365"])
    print(f"fetched {len(rows)} rows from draftkings+bet365 "
          f"(credits remaining: {c.quota})")

    kept = [r for r in rows if _usable(r)]
    mapped = Counter()
    unmapped = Counter()
    for r in kept:
        m = normalize_market(r.get("market_key") or "", r.get("line"))
        (mapped if m else unmapped)[r.get("market_key")] += 1
    print(f"\nusable rows: {len(kept)}/{len(rows)} "
          f"(dropped DFS-flat-payout, junk names, null lines)")
    print(f"mapped to an Odds API market: {sum(mapped.values())}")
    for m, n in mapped.most_common(10):
        print(f"    {n:>5}  {m}")
    print(f"\nUNMAPPED (skipped -- add to PARLAY_TO_ODDS_MARKET if wanted): "
          f"{sum(unmapped.values())}")
    for m, n in unmapped.most_common(10):
        print(f"    {n:>5}  {m}")

    index = index_props(rows)
    two_sided = sum(1 for lines in index.values()
                    for bl in lines
                    if bl.over_american is not None and bl.under_american is not None)
    total = sum(len(v) for v in index.values())
    print(f"\nindex: {len(index)} (player, market) keys | {total} BookLines | "
          f"{two_sided} two-sided ({two_sided / max(total, 1):.0%} devig-able)")
    ks = [k for k in index if k[1] in ("pitcher_strikeouts", "batter_strikeouts")]
    print(f"strikeout split check: {len(ks)} keys -- "
          f"{sum(1 for k in ks if k[1] == 'pitcher_strikeouts')} pitcher, "
          f"{sum(1 for k in ks if k[1] == 'batter_strikeouts')} batter")


if __name__ == "__main__":
    _self_test()
