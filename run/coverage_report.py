"""The mapping, as a report you can actually read.

    python -m run.coverage_report            # write data/coverage_report.json
    python -m run.coverage_report --print    # and print a text summary

Two levels, because that is how the question is actually asked:

  1. PrizePicks league -> ParlayAPI sport_key, with coverage
  2. within a league, PrizePicks stat -> ParlayAPI market_key, with coverage

A notification cannot carry this and should not try. The UI serves it at
/coverage, which is already reachable from a phone over Tailscale, and the
daily audit links to it.

WHAT "COVERAGE" MEANS HERE, PRECISELY
-------------------------------------
Three different numbers get called coverage and they answer different
questions, so all three are reported:

  mapped      board rows whose stat has SOME market key configured
  priceable   of those, the ones whose market is actually quoted TWO-SIDED by
              at least one book -- the only ones that can be devigged
  books       how many books quote it, because one book is a thin reference
              and three agreeing is a price

A stat can be mapped and still unpriceable if the market exists but nobody
quotes both sides. Reporting only "mapped" hides that, and it is the gap that
matters: it looks like coverage and produces nothing.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_JSON = ROOT / "data" / "coverage_report.json"


def build(probe: bool = True) -> dict:
    from batch_pickem.league_markets import (LEAGUES, NO_BOOK_REFERENCE,
                                             map_stat_for)
    from run.coverage_audit import all_sports, is_period_league, sport_markets
    from shared import db

    rows = db.connect().execute(
        "SELECT league, stat, COUNT(*) n, COUNT(DISTINCT player_key) players "
        "FROM board WHERE league IS NOT NULL GROUP BY league, stat").fetchall()

    sports_by_key = {}
    try:
        for s in all_sports():
            sports_by_key[s.get("key")] = s
    except Exception as e:                      # noqa: BLE001
        print(f"  (sports listing unavailable: {type(e).__name__})")

    # market_key -> {books, snapshots} per sport, fetched once per sport.
    market_cache: dict[str, dict] = {}

    def markets_for_sport(key: str) -> dict:
        """CANONICAL market key -> coverage, for one sport.

        Indexed by the canonical name, not the feed's own. There are two
        namespaces and they are easy to conflate: the feed emits `player_hits`
        while LEAGUE_MARKETS holds `batter_hits`, and normalize_market
        translates between them. Comparing a map's values against raw feed keys
        makes every MLB market look unquoted -- measured at "priceable 0.0%"
        for the one league that demonstrably works.

        Both names are kept, because the raw one is what a human sees in the
        API and the canonical one is what the code matches on.
        """
        from shared.feeds.parlayapi import normalize_market

        if key in market_cache:
            return market_cache[key]
        out = {}
        if probe and key:
            try:
                for m in sport_markets(key):
                    raw = m.get("key")
                    canon = None
                    try:
                        canon = normalize_market(raw, None)
                    except Exception:           # noqa: BLE001
                        pass
                    info = {"books": m.get("bookmakers") or [],
                            "snapshots": m.get("total_snapshots") or 0,
                            "label": m.get("label"), "feed_key": raw,
                            # Kept on the row so the sport view can find the
                            # stat that mapped it. Without this, collapsing to
                            # the feed key loses the canonical name the maps
                            # actually use, and every MLB market reads as
                            # unused -- 0 of 589 against a league view saying
                            # 86% priceable, from the same data.
                            "canonical": canon}
                    # Index under both so a lookup by either name resolves.
                    out.setdefault(raw, info)
                    if canon and canon != raw:
                        prev = out.get(canon)
                        if not prev or info["snapshots"] > prev["snapshots"]:
                            out[canon] = info
            except Exception as e:              # noqa: BLE001
                print(f"  ({key}: {type(e).__name__})")
        market_cache[key] = out
        return out

    leagues: dict[str, dict] = {}
    for r in rows:
        lg = (r["league"] or "").upper()
        leagues.setdefault(lg, {"stats": [], "rows": 0, "players": 0})
        leagues[lg]["stats"].append(
            {"stat": r["stat"], "rows": r["n"], "players": r["players"]})
        leagues[lg]["rows"] += r["n"]

    out_leagues = []
    for lg, e in sorted(leagues.items(), key=lambda x: -x[1]["rows"]):
        cfg = LEAGUES.get(lg)
        sport_key = cfg["sport_key"] if cfg else None
        sport = sports_by_key.get(sport_key) or {}
        mk = markets_for_sport(sport_key) if sport_key else {}

        stats = []
        mapped_rows = priceable_rows = 0
        for s in sorted(e["stats"], key=lambda x: -x["rows"]):
            market = None
            try:
                market = map_stat_for(lg, s["stat"])
            except Exception:                   # noqa: BLE001
                pass
            info = mk.get(market) if market else None
            books = info["books"] if info else []
            if market:
                mapped_rows += s["rows"]
                if books:
                    priceable_rows += s["rows"]
            stats.append({
                "stat": s["stat"], "rows": s["rows"], "players": s["players"],
                "market_key": market,
                "market_label": info["label"] if info else None,
                "books": books, "n_books": len(books),
                "snapshots": info["snapshots"] if info else 0,
                "status": ("priceable" if (market and books)
                           else "mapped_no_book" if market
                           else "unmapped"),
            })

        out_leagues.append({
            "league": lg,
            "board_rows": e["rows"],
            "n_stats": len(stats),
            "sport_key": sport_key,
            "sport_title": sport.get("title"),
            "sport_group": sport.get("group"),
            "sport_active": sport.get("active"),
            "period_league": is_period_league(lg),
            "rejected_reason": (NO_BOOK_REFERENCE.get(lg)
                                or NO_BOOK_REFERENCE.get(lg.title())
                                or NO_BOOK_REFERENCE.get(lg.capitalize())),
            "mapped_rows": mapped_rows,
            "priceable_rows": priceable_rows,
            "mapped_pct": round(mapped_rows / e["rows"], 4) if e["rows"] else 0,
            "priceable_pct": round(priceable_rows / e["rows"], 4) if e["rows"] else 0,
            "sport_market_count": len(mk),
            "stats": stats,
        })

    # ---- the same data from the sport's side ----
    #
    # The league view answers "what of my board can I price". This answers the
    # opposite and more useful question for growing coverage: "what do the
    # books quote that I am not using". A market with 14 books and 20,000
    # snapshots that no stat maps to is either an opportunity or a prop
    # PrizePicks does not offer -- and you cannot tell which without seeing it.
    # Built from the CONFIGURED stat maps, not from today's board. A mapping
    # exists in code whether or not the league is in season -- WNBA, NHL and
    # WORLD CUP all have complete maps and zero rows right now -- and driving
    # this off board rows made their sports vanish from the view entirely.
    # Board rows enrich a row where they exist and are 0 where they do not.
    board_rows_for = {(l["league"], s["stat"]): s["rows"]
                      for l in out_leagues for s in l["stats"]}
    used: dict[str, list] = {}
    for lname, cfg in LEAGUES.items():
        skey = cfg.get("sport_key")
        for stat, market in (cfg.get("stat_map") or {}).items():
            if not market:
                continue
            used.setdefault(f"{skey}|{market}", []).append({
                "league": lname, "stat": stat,
                "rows": board_rows_for.get((lname.upper(), stat), 0)
                        or board_rows_for.get((lname.upper(), stat.title()), 0),
            })

    # Probe every configured sport, in season or not, so the view covers what
    # is configured rather than what happens to be posted today.
    for cfg in LEAGUES.values():
        if cfg.get("sport_key"):
            markets_for_sport(cfg["sport_key"])

    out_sports = []
    for key, mk in sorted(market_cache.items()):
        if not key:
            continue
        s = sports_by_key.get(key) or {}
        # Every configured league for this sport, whether or not it has rows.
        leagues_here = [name for name, c in LEAGUES.items()
                        if c.get("sport_key") == key]
        on_board_here = {l["league"] for l in out_leagues
                         if l["sport_key"] == key}
        markets = []
        seen_feed = set()
        for name, info in mk.items():
            # market_cache is indexed under both the feed key and the canonical
            # one, so collapse back to one row per real market.
            fk = info.get("feed_key")
            if fk in seen_feed:
                continue
            seen_feed.add(fk)
            canon = info.get("canonical")
            # Try every name this market answers to. A map holds the canonical
            # one, the API shows the feed one, and they are often different.
            mapped_from = (used.get(f"{key}|{canon}")
                           or used.get(f"{key}|{name}")
                           or used.get(f"{key}|{fk}") or [])
            markets.append({
                "market_key": canon or fk,
                "feed_key": fk,
                "label": info.get("label"),
                "books": info.get("books") or [],
                "n_books": len(info.get("books") or []),
                "snapshots": info.get("snapshots") or 0,
                "mapped_from": mapped_from,
                "used": bool(mapped_from),
            })
        markets.sort(key=lambda m: (not m["used"], -(m["snapshots"] or 0)))
        out_sports.append({
            "sport_key": key,
            "title": s.get("title"),
            "group": s.get("group"),
            "active": s.get("active"),
            "leagues": leagues_here,
            "in_season": bool(on_board_here),
            "market_count": len(markets),
            "used_markets": sum(1 for m in markets if m["used"]),
            # Capped: MLB alone lists 539 markets and the page has to render on
            # a phone. Used ones sort first so nothing mapped is ever cut.
            "markets": markets[:120],
            "truncated": len(markets) > 120,
        })

    # ---- plain catalogues, for reference ----
    #
    # The two analysis views above only show what is configured. These are the
    # raw vocabularies on each side: every league PrizePicks posts, and every
    # sport ParlayAPI carries. Useful for answering "is there even a sport for
    # this" without running a probe, and for spotting a league worth adding.
    catalogue_leagues = [{
        "league": l["league"],
        "board_rows": l["board_rows"],
        "n_stats": l["n_stats"],
        "sport_key": l["sport_key"],
        "configured": bool(l["sport_key"]),
        "period_league": l["period_league"],
        "rejected_reason": l["rejected_reason"],
        "priceable_pct": l["priceable_pct"],
        "on_board": True,
    } for l in out_leagues]

    # Configured leagues with nothing on the board today still belong in the
    # list. Leaving them out made WNBA, NHL and WORLD CUP look unmapped when
    # they are simply out of season, and "absent" and "unconfigured" are very
    # different problems.
    on_board = {l["league"] for l in out_leagues}
    for name, cfg in LEAGUES.items():
        if name.upper() in on_board:
            continue
        catalogue_leagues.append({
            "league": name, "board_rows": 0, "n_stats": 0,
            "sport_key": cfg.get("sport_key"), "configured": True,
            "period_league": False, "rejected_reason": None,
            "priceable_pct": 0.0, "on_board": False,
        })

    # From LEAGUES, not from board presence. A configured league with no rows
    # today -- WNBA, NHL and WORLD CUP are all out of season -- was reading as
    # unconfigured, which invites someone to "fix" a mapping that has been
    # correct the whole time.
    configured_keys = {c["sport_key"] for c in LEAGUES.values() if c.get("sport_key")}
    catalogue_sports = sorted(
        ({"key": s.get("key"), "title": s.get("title"),
          "group": s.get("group"), "description": s.get("description"),
          "active": s.get("active"),
          "configured": s.get("key") in configured_keys}
         for s in sports_by_key.values()),
        key=lambda s: ((s["group"] or "~"), (s["title"] or s["key"] or "")))

    total = sum(l["board_rows"] for l in out_leagues)
    return {
        "catalogue": {"leagues": catalogue_leagues,
                      "sports": catalogue_sports,
                      "n_sports": len(catalogue_sports)},
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "board_rows": total,
        "mapped_rows": sum(l["mapped_rows"] for l in out_leagues),
        "priceable_rows": sum(l["priceable_rows"] for l in out_leagues),
        "n_leagues": len(out_leagues),
        "leagues": out_leagues,
        "sports": out_sports,
    }


def as_text(rep: dict, max_stats: int = 12) -> str:
    L = []
    tot = rep["board_rows"] or 1
    L.append(f"PrizePicks board -> ParlayAPI coverage   "
             f"{rep['generated_at']}")
    L.append(f"{rep['board_rows']:,} rows across {rep['n_leagues']} leagues   "
             f"mapped {rep['mapped_rows']/tot*100:.1f}%   "
             f"priceable {rep['priceable_rows']/tot*100:.1f}%")
    L.append("")
    for lg in rep["leagues"]:
        head = (f"{lg['league']:<10} {lg['board_rows']:>6} rows  "
                f"mapped {lg['mapped_pct']*100:>5.1f}%  "
                f"priceable {lg['priceable_pct']*100:>5.1f}%")
        if lg["sport_key"]:
            head += f"  -> {lg['sport_key']} ({lg.get('sport_title') or '?'})"
        elif lg["period_league"]:
            head += "  -> period/season prop, books quote the full game"
        elif lg["rejected_reason"]:
            head += f"  -> {lg['rejected_reason'][:50]}"
        else:
            head += "  -> NOT CONFIGURED"
        L.append(head)
        for s in lg["stats"][:max_stats]:
            if s["market_key"]:
                tail = (f"{s['market_key']}  {s['n_books']} book(s)"
                        if s["books"] else
                        f"{s['market_key']}  NO BOOK QUOTES IT")
            else:
                tail = "-"
            L.append(f"    {s['stat']:<28} {s['rows']:>5}  {tail}")
        if len(lg["stats"]) > max_stats:
            L.append(f"    … {len(lg['stats']) - max_stats} more stat(s)")
        L.append("")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description="board-to-ParlayAPI coverage report")
    ap.add_argument("--print", action="store_true")
    ap.add_argument("--no-probe", action="store_true")
    args = ap.parse_args()
    rep = build(probe=not args.no_probe)
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(rep, indent=2), encoding="utf-8")
    print(f"wrote {OUT_JSON.relative_to(ROOT)}  "
          f"({OUT_JSON.stat().st_size/1024:.0f} KB)")
    if args.print:
        print()
        print(as_text(rep))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
