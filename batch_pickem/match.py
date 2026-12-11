"""Match PrizePicks projections to sharp sportsbook props and devig them.

Two pure stages (offline-testable) plus one live orchestration stage:

  index_book_props(events_odds)  -> {(player_key, market): [BookLine, ...]}
  match_board(pp_rows, index)    -> [MatchedProp, ...]
  run()                          -> fetch live from Odds API, then the above

A MatchedProp attaches the sportsbook's consensus no-vig probability to a
PrizePicks line -- the sharp signal the entry optimizer (next stage) turns
into EV. It does NOT itself decide bets.
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from shared.quotes import BookLine
from batch_pickem import line_shift
from batch_pickem.league_markets import CHEAP_MARKETS, LEAGUES, map_stat_for, markets_for
from batch_pickem.mlb_markets import ALL_MLB_MARKETS, map_stat
from shared.names import best_match, name_key
from shared.leagues import base_league

ROOT = Path(__file__).resolve().parent.parent
BOARD_JSONL = ROOT / "data" / "board_latest.jsonl"


def _utcnow_iso() -> str:
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# BookLine moved to shared/quotes.py -- prediction/ needs the same primitive,
# and shared/feeds/parlayapi.py builds them, so leaving it here would have made
# shared/ depend on batch_pickem/. Re-exported above for existing callers.


@dataclass
class MatchedProp:
    league: str
    player: str
    player_team: str
    pp_stat: str
    market: str
    pp_line: float
    pp_tier: str
    pp_is_discounted: bool
    book_line: float | None
    line_match: bool
    n_books: int
    fair_prob_over: float | None
    fair_prob_under: float | None
    one_sided: bool = False  # soccer-style Over-only market: haircut estimate,
                             # weaker than a true two-sided devig
    # Spread between the books that priced this, max-min in probability.
    # None = only one book quoted it, so disagreement is unmeasurable -- which
    # is NOT the same as the books agreeing, and must not be read as 0.0.
    # Absent from matched files written before 2026-08-26; consumers treat a
    # missing value as unknown and apply no penalty.
    dispersion: float | None = None
    books: list[str] = field(default_factory=list)
    # P(over) AT THE PRIZEPICKS LINE when the books quoted only other lines
    # (line_match False) -- batch_pickem/line_shift.py. fair_prob_over above
    # keeps meaning "at book_line"; these never replace it. shift_guard names
    # why the shifted price should not be trusted (None = it passed).
    # corr_bets ignores all four unless config `line_shift_legs` is true.
    shift_prob_over: float | None = None
    shift_method: str | None = None      # bracket | normal | negbin | poisson
    shift_sd: float | None = None
    shift_guard: str | None = None


# One-sided markets can't be devigged; we shave an assumed half-margin off the
# single quoted side instead. Soccer prop overrounds run ~10-14% two-way, so
# ~6% on the quoted side. An estimate, not a devig -- flagged via one_sided.
ONE_SIDED_VIG_HAIRCUT = 0.06


def index_book_props(events_odds: list[dict]) -> dict[tuple[str, str], list[BookLine]]:
    """Flatten Odds API event-odds JSON into BookLine records.

    Player props pair as two outcomes (Over/Under) sharing a player
    (`description`) and line (`point`). We join them per book/market/player/line.
    """
    index: dict[tuple[str, str], list[BookLine]] = defaultdict(list)
    for event in events_odds:
        for bm in event.get("bookmakers", []):
            book = bm.get("key", "?")
            for market in bm.get("markets", []):
                mkey = market.get("key")
                if not mkey:
                    continue
                # group outcomes by (player, point) to pair over/under
                pairs: dict[tuple[str, float], dict[str, float]] = defaultdict(dict)
                for oc in market.get("outcomes", []):
                    player = oc.get("description") or oc.get("name") or ""
                    point = oc.get("point")
                    side = (oc.get("name") or "").lower()
                    price = oc.get("price")
                    if point is None or side not in ("over", "under"):
                        continue
                    pairs[(player, point)][side] = price
                for (player, point), sides in pairs.items():
                    index[(name_key(player), mkey)].append(
                        BookLine(
                            book=book,
                            player=player,
                            market=mkey,
                            point=float(point),
                            over_american=sides.get("over"),
                            under_american=sides.get("under"),
                        )
                    )
    return index


def write_lines_atomic(path: Path, lines) -> None:
    """Write `lines` (one per row) to `path` via a temp file and a rename.

    run.poll_board rewrites this file every 10 minutes and the 5PM report
    reads it, so a plain open("w") lets the reader see a half-written match.
    The rename can lose to a reader holding the file open on Windows; a few
    short retries, then a direct write -- a torn read is the old behaviour,
    not a new failure.
    """
    import os
    import time as _time

    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        for line in lines:
            f.write(line + "\n")
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            _time.sleep(0.2 * (attempt + 1))
    path.write_text(tmp.read_text(encoding="utf-8"), encoding="utf-8")
    tmp.unlink(missing_ok=True)


def _consensus_at_line(
    lines: list[BookLine], method: str
) -> tuple[float | None, float | None, list[str], bool]:
    """Median no-vig P(over)/P(under) across books that quoted this line.

    Prefers two-sided devig. If NO book quotes an under (soccer-style
    Over-only markets), falls back to the haircut estimate and reports
    one_sided=True so downstream consumers can weight accordingly.
    """
    overs, books = [], []
    for bl in lines:
        p = bl.devigged_over(method)
        if p is not None:
            overs.append(p)
            books.append(bl.book)
    if overs:
        p_over = statistics.median(overs)
        return p_over, 1.0 - p_over, books, False, _dispersion(overs)

    # one-sided fallback
    for bl in lines:
        if bl.over_american is not None:
            from shared.devig import american_to_prob
            overs.append(american_to_prob(bl.over_american) * (1 - ONE_SIDED_VIG_HAIRCUT))
            books.append(bl.book)
    if not overs:
        return None, None, [], False, None
    p_over = statistics.median(overs)
    return p_over, 1.0 - p_over, books, True, _dispersion(overs)


def _dispersion(probs: list[float]) -> float | None:
    """How far apart the books are, as max-min in probability.

    None when a single book quoted it -- "books agree" and "there is only one
    book" are different states, and collapsing them to 0.0 would award perfect
    agreement to a market nobody corroborated.

    Max-min rather than the MAD used in research/fairvalue.py: with 2-4 books a
    median absolute deviation is degenerate, and the whole point here is to
    catch the outlier, not to be robust to it.
    """
    return (max(probs) - min(probs)) if len(probs) > 1 else None


def _points_consensus(by_point: dict[float, list[BookLine]],
                      method: str) -> dict[float, float]:
    """{book point: median two-sided devigged P(over)} -- the ladder
    line_shift.bracket() reads. One-sided points are left out: a haircut
    estimate is not a price to interpolate between."""
    out = {}
    for pt, bls in by_point.items():
        ps = [p for p in (bl.devigged_over(method) for bl in bls) if p is not None]
        if ps:
            out[pt] = statistics.median(ps)
    return out


def match_board(
    pp_rows: list[dict[str, Any]],
    index: dict[tuple[str, str], list[BookLine]],
    method: str = "multiplicative",
    spreads: dict | None = None,
    dispersion: dict | None = None,
) -> list[MatchedProp]:
    """Join PrizePicks rows to book props, devigging at the matched line.

    Line handling: prefer the book line equal to the PrizePicks line (direct,
    apples-to-apples). If no book quotes that exact line, fall back to the
    nearest book line and flag line_match=False -- a line difference is itself
    signal (PrizePicks may be offering a softer number).
    """
    # candidate player names per market, for fuzzy matching
    names_by_market: dict[str, dict[str, str]] = defaultdict(dict)
    for (pkey, mkey), lines in index.items():
        for bl in lines:
            names_by_market[mkey].setdefault(bl.player, pkey)

    matched: list[MatchedProp] = []
    for row in pp_rows:
        market = map_stat_for(row.get("league", "MLB"), row.get("stat_type"))
        if not market:
            continue
        pp_line = row.get("line_score")
        if pp_line is None:
            continue
        pp_line = float(pp_line)
        player = row.get("player_display_name") or ""

        lines = index.get((name_key(player), market))
        if not lines:
            # fuzzy fallback within the same market
            hit = best_match(player, names_by_market.get(market, {}))
            if hit:
                lines = index.get((hit[1], market))
        if not lines:
            continue

        # pick the book line closest to the PrizePicks line
        by_point: dict[float, list[BookLine]] = defaultdict(list)
        for bl in lines:
            by_point[bl.point].append(bl)
        exact = by_point.get(pp_line)
        if exact:
            chosen_point, chosen = pp_line, exact
        else:
            chosen_point = min(by_point, key=lambda pt: abs(pt - pp_line))
            chosen = by_point[chosen_point]

        p_over, p_under, books, one_sided, disp = _consensus_at_line(chosen, method)
        if p_over is None:
            continue

        shift = None
        if chosen_point != pp_line:
            if spreads is None:
                spreads = line_shift.fit_spreads()
            if dispersion is None:
                dispersion = line_shift.fit_dispersion()
            ages = [bl.age_s for bl in chosen if bl.age_s is not None]
            shift = line_shift.price(
                row.get("stat_type", ""), pp_line, chosen_point, p_over,
                _points_consensus(by_point, method), len(set(books)), spreads,
                one_sided=one_sided, max_age_s=max(ages) if ages else None,
                league=base_league(row.get("league", "")),
                dispersion=dispersion)

        matched.append(
            MatchedProp(
                league=row.get("league", ""),
                player=player,
                player_team=row.get("player_team", "") or "",
                pp_stat=row.get("stat_type", ""),
                market=market,
                pp_line=pp_line,
                pp_tier=row.get("tier", "standard"),
                pp_is_discounted=bool(row.get("is_discounted")),
                book_line=chosen_point,
                line_match=(chosen_point == pp_line),
                # DISTINCT books, not price quotes. _consensus_at_line appends
                # one entry per quote, and a book can quote the same point
                # twice, so len(books) overcounted: on 2026-08-25, 44 of 2027
                # rows claiming "3+ books" had only 2 distinct ones. That is
                # the exact threshold _confidence() gates HIGH on, so the
                # inflation showed up as a false trust label on the report.
                n_books=len(set(books)),
                fair_prob_over=round(p_over, 4),
                fair_prob_under=round(p_under, 4),
                one_sided=one_sided,
                dispersion=disp,
                books=sorted(set(books)),
                shift_prob_over=shift.prob_over if shift else None,
                shift_method=shift.method if shift else None,
                shift_sd=shift.sd if shift else None,
                shift_guard=shift.guard if shift else None,
            )
        )
    return matched


def load_board(path: Path = BOARD_JSONL, league: str = "MLB") -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            if row.get("league") == league:
                rows.append(row)
    return rows


def run_all(cheap: bool = True, limit_events: int | None = None) -> list[MatchedProp]:
    """Match every league that has both board rows and a sportsbook config.

    Writes ALL leagues' matches to matched_latest.jsonl (one combined file).
    """
    from shared.feeds.oddsapi import OddsClient

    import datetime as _dt

    client = OddsClient()
    now = _utcnow_iso()
    # Books only post props close to game time; probing games further out
    # wastes calls (75 empty NFL probes, once). 36h covers tonight + tomorrow.
    horizon = (_dt.datetime.now(_dt.timezone.utc)
               + _dt.timedelta(hours=36)).strftime("%Y-%m-%dT%H:%M:%SZ")
    all_matched: list[MatchedProp] = []
    for league, cfg in LEAGUES.items():
        pp_rows = load_board(league=league)
        if not pp_rows:
            print(f"{league}: no board rows, skipping")
            continue
        markets = CHEAP_MARKETS.get(league) if cheap else markets_for(league)
        events = client.list_events(cfg["sport_key"])
        upcoming = [e for e in events
                    if now < e.get("commence_time", "") <= horizon]
        if limit_events:
            upcoming = upcoming[:limit_events]
        print(f"{league}: {len(pp_rows)} board rows | {len(upcoming)} upcoming games "
              f"| {len(markets)} markets | est quota ~{len(upcoming) * len(markets)}")
        events_odds = []
        for ev in upcoming:
            try:
                events_odds.append(
                    client.event_player_props(ev["id"], markets, cfg["sport_key"])
                )
            except RuntimeError as e:
                print(f"  event {ev.get('id')}: {e}")
        index = index_book_props(events_odds)
        matched = match_board(pp_rows, index)
        print(f"{league}: matched {len(matched)} props "
              f"(quota remaining: {client.quota.remaining})")
        all_matched.extend(matched)

    out = ROOT / "data" / "matched_latest.jsonl"
    write_lines_atomic(out, (json.dumps(asdict(m)) for m in all_matched))
    print(f"\nTotal matched: {len(all_matched)} -> {out}")
    return all_matched


# Books used for the daily consensus. Chosen for two-sided coverage (devig
# needs both prices) rather than brand: on a full MLB board these quote both
# sides on ~99% of rows. Each costs 3 credits per league.
#
# ORDER NO LONGER MATTERS. It used to: books[0] was the probe that decided
# whether run_all_parlay looked at a league at all, so the widest coverage had
# to go first. That gate is gone (see run_all_parlay) and every book is asked
# for every league, which is what stops one book's bad minute from discarding
# a sport.
#
# The ordering rationale had also gone stale. "bet365 89.4%, draftkings 53.2%"
# was measured on MLB on 2026-08-25; by 2026-09-23 draftkings led on MLB
# (4,881 vs 4,642) and WNBA (466 vs 268) and was the only one of the three
# carrying NBA or NHL at all. A probe book chosen once and never re-measured
# is a coverage decision nobody is making any more.
#
# hardrock dropped 2026-08-25 -- 5.5% coverage costs the same 3 credits as
# bet365's 89.4%, and it rarely supplied the SECOND opinion on a prop that
# didn't already have one, which is the only thing extra books buy us.
DAILY_BOOKS = ["bet365", "draftkings", "fanatics"]

# The rest of the sportsbooks the live app (phx/board_live) streams, for
# `daily.py --more-books`. Off by default in daily.py itself; the scheduled
# 17:00 run passes it (run_daily.cmd, operator's call on 2026-10-20) because
# more books changes the report's plays. The 10-minute poller does not.
# Measured 2026-10-15: the two apps agreed to within 0.01 at the exact line
# when they used the SAME books, and most of their disagreement came from
# Python seeing 3 books where Elixir saw up to 11. These are the non-DFS
# books in that night's Elixir match archive (DFS apps are dropped by
# index_props anyway). 8 x 3 credits per league: ~120 credits a run.
EXTRA_DAILY_BOOKS = ["fanduel", "caesars", "pinnacle", "parx", "novig",
                     "betmgm", "betrivers", "fliff"]


def feed_markets_for(client, league: str, sport_key: str) -> list[str]:
    """The feed's OWN market keys for everything this league prices.

    THE TWO NAMESPACES, and why this cannot be `markets_for(league)`. The feed
    quotes `player_receiving_yards`; LEAGUE_MARKETS holds the canonical
    `player_reception_yds`; normalize_market/2 translates at index time. /props'
    `markets` parameter matches the FEED's spelling, so passing the canonical
    names returns an untruncated, confident response with the four
    highest-volume NFL markets simply absent -- and nothing warns, which makes
    it worse than the truncation it was meant to fix.

    Derived from the free /props/markets listing rather than a hardcoded inverse
    of PARLAY_TO_ODDS_MARKET, so a feed that renames or adds a spelling is picked
    up on the next run instead of going quietly missing. That exact failure has
    already happened once here: the feed emitted player_pts_rebs_asts,
    player_points_rebounds_assists and player_pra for one WNBA market inside the
    same 35-second window.

    Returns [] when the listing cannot be read, which props() treats as "no
    narrowing" -- the old unnarrowed behaviour, truncation warning included.
    That is the right fallback: a degraded fetch beats no fetch.
    """
    from shared.feeds.parlayapi import normalize_market

    wanted = set(markets_for(league))
    if not wanted:
        return []

    try:
        listing = client.prop_markets(sport_key)
    except Exception as exc:                        # noqa: BLE001
        print(f"  {league}: cannot list markets ({type(exc).__name__}: {exc}) "
              f"-- falling back to an unnarrowed /props call", file=sys.stderr)
        return []

    keys = []
    for m in listing:
        fk = m.get("key")
        if not fk:
            continue
        # player_strikeouts is TWO markets and normalize_market needs the line
        # to tell them apart, so it answers None here and would be dropped.
        # Probe both sides: if either batter or pitcher strikeouts is mapped,
        # the feed key has to be requested.
        if fk == "player_strikeouts":
            if {"batter_strikeouts", "pitcher_strikeouts"} & wanted:
                keys.append(fk)
            continue
        try:
            if normalize_market(fk, None) in wanted:
                keys.append(fk)
        except Exception:                           # noqa: BLE001
            continue

    return sorted(set(keys))


def fallback_books(client, sport_key: str, league: str, exclude: list[str],
                   limit: int = 4) -> list[str]:
    """Books the FREE /props/markets listing says quote this league's mapped
    markets, most markets first, DFS apps and `exclude` left out.

    For leagues DAILY_BOOKS does not carry at all. Measured 2026-10-15: NHL's
    mapped markets are quoted by fliff, novig, bovada and fanduel and by none
    of bet365 / draftkings / fanatics, so every NHL board row (1,300+) went
    unpriced; WNBA's by fliff, pinnacle and bovada.
    """
    from collections import Counter

    from shared.feeds.parlayapi import DFS_BOOKS, normalize_market

    wanted = set(markets_for(league))
    try:
        listing = client.prop_markets(sport_key)
    except Exception:                               # noqa: BLE001
        return []
    seen: Counter = Counter()
    for m in listing:
        if normalize_market(m.get("key") or "", 0.5) not in wanted:
            continue
        for b in m.get("bookmakers") or []:
            if b not in DFS_BOOKS and b not in exclude:
                seen[b] += 1
    return [b for b, _ in seen.most_common(limit)]


def run_all_parlay(books: list[str] | None = None,
                   fallback: bool = False,
                   out: Path | None = None) -> list[MatchedProp]:
    """Match every league using ParlayAPI instead of The Odds API.

    Same output file and same MatchedProp rows as run_all() -- only the source
    changes. Costs 3 credits per (book, league) regardless of slate size, vs
    The Odds API's (#markets x #events), so there is no per-event budgeting.

    THERE IS, HOWEVER, EVERY REASON TO RESTRICT MARKETS, which this used not to
    do -- the sentence here used to end "and no reason to restrict markets". An
    unnarrowed /props call is capped at 5,000 rows, and the cap does not spend
    itself on the markets you price: measured on draftkings/americanfootball_nfl
    on 2026-10-04, those 5,000 rows covered 133 market keys and yielded 283
    usable ones, while the same call narrowed to the 15 feed keys NFL actually
    prices returned 940 rows, no truncation, 775 usable, for the same 3 credits.
    player_pass_yds, player_rush_yds and player_reception_yds -- the three
    biggest props on the board -- were being cut to zero on some runs. See
    feed_markets_for/3 for why the list must be the FEED's spellings, and
    ParlayClient.props/3 for the split-on-truncation fallback (3 more credits
    per split, and it has not been needed since: 15 markets came back at a fifth
    of the cap).

    Adds one free /props/markets listing per league, shared by every book.

    `out` defaults to data/matched_latest.jsonl, which the report and the
    closing-line snapshot read; a side-by-side comparison of two book sets
    passes its own path so it cannot replace the real match.
    """
    from shared.feeds.parlayapi import ParlayClient, index_props

    books = books or DAILY_BOOKS
    client = ParlayClient()
    all_matched: list[MatchedProp] = []
    for league, cfg in LEAGUES.items():
        pp_rows = load_board(league=league)
        if not pp_rows:
            print(f"{league}: no board rows, skipping")
            continue
        # /events costs 0 credits, so a genuinely empty league is free to spot.
        if not client.list_events(cfg["sport_key"]):
            print(f"{league}: no upcoming events, skipping (0 credits)")
            continue
        # The free /events check above is necessary but NOT sufficient:
        # ParlayAPI lists NBA events in August that no book actually prices,
        # so a league can pass it and still cost credits to learn there are no
        # props. That waste was the reason for the single-book probe, and is
        # now simply accepted -- see below.
        #
        # EVERY BOOK, NOT A PROBE. This used to ask books[0] alone and skip
        # the league entirely if that one call came back empty or failed --
        # one book deciding whether a whole sport got looked at.
        #
        # It cost real coverage twice over. On 2026-09-23 a single 503 on
        # bet365 discarded MLB's 7,525 board rows for the day (now also
        # retried, in shared/feeds/parlayapi.py). And measured across every
        # configured league the same evening:
        #
        #     league  bet365  draftkings  fanatics
        #     MLB       4642        4881      1764
        #     WNBA       268         466         0
        #     NBA          0          41         0   <- skipped daily
        #     NHL          0           7        -1   <- skipped daily
        #
        # NBA and NHL were being dropped every day because the probe book had
        # nothing while another book did. The comment justifying the order
        # ("bet365 89.4%, draftkings 53.2%") was measured on MLB in August and
        # is no longer true even there.
        #
        # THE THRIFT IT BOUGHT IS OBSOLETE. Probing capped a dormant league at
        # 3 credits instead of 9, sized for the 1,000/month free tier this was
        # written against. On the current 1,000,000/month plan the whole daily
        # match is ~45 credits, so the saving is noise and the single point of
        # failure was the entire cost. The free /events check above still
        # skips genuinely dormant leagues for nothing.
        # ONE FREE LISTING PER LEAGUE, shared by every book: /props/markets is
        # 0 credits but it is still a round trip, and all three books are asked
        # for the same markets.
        feed_markets = feed_markets_for(client, league, cfg["sport_key"])

        rows: list[dict] = []
        failures: list[tuple[str, Exception]] = []
        for book in books:
            try:
                rows.extend(client.props(cfg["sport_key"], book, feed_markets))
            except RuntimeError as e:
                failures.append((book, e))

        # AN ERROR AND AN EMPTY BOARD ARE DIFFERENT ANSWERS, and printing the
        # same sentence for both is how MLB vanished silently. "no props" is
        # the expected outcome for a dormant league; a league lost to failed
        # calls is a GAP in the day's coverage and has to read like one. The
        # client already retries 503s, so reaching here means it stayed broken.
        if failures and not rows:
            names = ", ".join(b for b, _ in failures)
            print(f"!! {league}: SKIPPED -- every book failed after retries "
                  f"({names}), so this league is missing from today's match "
                  f"entirely. {failures[0][1]}", file=sys.stderr)
            continue
        # A LEAGUE THE DAILY BOOKS DO NOT CARRY. Off unless asked for: the
        # 17:00 report keeps its own book set, and run.poll_board passes
        # fallback=True so NHL/WNBA lines still get priced for the closing-line
        # and grading record.
        if not rows and not failures and fallback:
            extra = fallback_books(client, cfg["sport_key"], league, books)
            for book in extra:
                try:
                    rows.extend(client.props(cfg["sport_key"], book, feed_markets))
                except RuntimeError as e:
                    failures.append((book, e))
            if extra:
                print(f"  {league}: none of {', '.join(books)} quote it; "
                      f"fell back to {', '.join(extra)} "
                      f"({3 * len(extra)} credits)")
        if not rows:
            print(f"{league}: no props from any of {len(books)} book(s), "
                  f"skipping ({3 * len(books)} credits spent)")
            continue
        if failures:
            # Partial coverage is still coverage, but say which book is
            # missing -- a thinner consensus changes what Consensus can
            # corroborate, and silently is the wrong way to learn that.
            names = ", ".join(b for b, _ in failures)
            print(f"  {league}: continuing WITHOUT {names} (failed after "
                  f"retries)", file=sys.stderr)

        print(f"{league}: {len(pp_rows)} board rows | "
              f"{len(books) - len(failures)}/{len(books)} books "
              f"| cost {3 * len(books)} credits")
        matched = match_board(pp_rows, index_props(rows))
        print(f"{league}: matched {len(matched)} props "
              f"(credits remaining: {client.quota})")
        all_matched.extend(matched)

    out = out or ROOT / "data" / "matched_latest.jsonl"
    write_lines_atomic(out, (json.dumps(asdict(m)) for m in all_matched))
    print(f"\nTotal matched: {len(all_matched)} -> {out}")
    return all_matched


def run(
    league: str = "MLB",
    sport_key: str = "baseball_mlb",
    limit_events: int | None = None,
    markets: list[str] | None = None,
):
    """Live: fetch Odds API props for the league and match against the board.

    Quota cost = len(markets) x limit_events (1 region). Keep the first run
    small (e.g. limit_events=2, markets=CHEAP_MLB_MARKETS) to verify the
    plumbing before spending the monthly free quota on a full slate.
    """
    from shared.feeds.oddsapi import OddsClient

    markets = markets or ALL_MLB_MARKETS
    pp_rows = load_board(league=league)
    print(f"PrizePicks {league} rows: {len(pp_rows)}")

    client = OddsClient()
    events = client.list_events(sport_key)
    # Skip games that have already started -- books pull player props at first
    # pitch, so in-progress/finished events return no props (and waste a call).
    now = _utcnow_iso()
    upcoming = [e for e in events if e.get("commence_time", "") > now]
    print(f"Events: {len(events)} total, {len(upcoming)} upcoming (not yet started)")
    events = upcoming
    if limit_events:
        events = events[:limit_events]
    est = len(events) * len(markets)
    print(f"Odds API events: {len(events)} | markets: {len(markets)} "
          f"| est. quota cost: ~{est} (remaining: {client.quota.remaining})")

    events_odds = []
    for ev in events:
        try:
            events_odds.append(client.event_player_props(ev["id"], markets, sport_key))
        except RuntimeError as e:
            print(f"  event {ev.get('id')}: {e}")
    print(f"Fetched props for {len(events_odds)} events "
          f"(quota remaining: {client.quota.remaining})")

    index = index_book_props(events_odds)
    matched = match_board(pp_rows, index)

    out = ROOT / "data" / "matched_latest.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for m in matched:
            f.write(json.dumps(asdict(m)) + "\n")
    print(f"Matched {len(matched)} props -> {out}")
    return matched


if __name__ == "__main__":
    import argparse
    import sys

    from batch_pickem.mlb_markets import CHEAP_MLB_MARKETS

    ap = argparse.ArgumentParser(description="Match PrizePicks board to sportsbook props")
    ap.add_argument("--limit-events", type=int, default=None,
                    help="cap number of games fetched per league (quota control)")
    ap.add_argument("--cheap", action="store_true",
                    help="use high-coverage market subsets (low quota)")
    ap.add_argument("--all-leagues", action="store_true",
                    help="match every configured league, not just MLB")
    ap.add_argument("--odds-api", action="store_true",
                    help="use the legacy Odds API source instead of ParlayAPI")
    args = ap.parse_args()

    try:
        if not args.odds_api:
            run_all_parlay()
        elif args.all_leagues:
            run_all(cheap=args.cheap, limit_events=args.limit_events)
        else:
            run(
                limit_events=args.limit_events,
                markets=CHEAP_MLB_MARKETS if args.cheap else None,
            )
    except RuntimeError as e:
        print(f"\n{e}", file=sys.stderr)
        sys.exit(1)
