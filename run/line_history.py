"""How one player's line and price moved as the game approached.

    python -m run.line_history --player "Justin Jefferson"
    python -m run.line_history --player "Matt McLain" --stat Hits
    python -m run.line_history --player "Tucker Kraft" --csv > kraft.csv
    python -m run.line_history --list            # what is available to chart

THE QUESTION THIS ANSWERS: for a given player and stat, did the PrizePicks line
move, did the book move, and did they move together or apart in the hours
before first pitch? That is the raw material for "is PrizePicks slow to
follow the market", which is where a real edge would live.

WHY NOT SQL. The obvious place to look is `v_board_vs_books`, which joins the
board to `quotes` -- but nothing has written `quotes` since run/stream.py was
retired on 2026-09-15, and the table was emptied outright on 2026-09-19, so it
now holds zero rows. The view is a LEFT JOIN, so it still returns one row per
board line with every book column NULL rather than erroring, which is worse.

The live equivalent is the event archive, written by BoardLive.Archive: one
JSONL line per match, carrying pp_line, book_line, the devigged probability,
the book that quoted it, and `secs_to_game` -- the countdown stamped at the
moment the quote was true. No join is needed because the matcher already did
it. SQLite cannot read that tree, hence a module rather than a view.

ONE ROW PER OBSERVATION, not per line change. The same quote re-arrives every
few seconds; this keeps them all rather than collapsing to changes only,
because "the line held for six hours" is itself a finding and a de-duplicated
series cannot distinguish it from "nobody was looking".

ONE SERIES PER GAME, and this is not a nicety. A player's Points tonight and
the same player's Points tomorrow are two different bets that share a name and
a stat. Pooled and sorted by countdown, tomorrow's 20-hours-out observation
sorts BEFORE tonight's 2-hours-out one, and the chart shows a line "moving"
between two games that never moved at all -- a fabricated finding, in the one
tool whose entire job is to detect movement. 30 of 1,356 player/stat pairs in
the archive span two dates right now, so this is the common case, not an edge
case.

Rows are therefore grouped by `pp_start_time`, which is on 100% of archived
rows (`projection_id` only from 2026-09-19, and a doubleheader would defeat a
date-only key anyway). One game is shown at a time; `--game` picks another.
"""

from __future__ import annotations

import argparse
import collections
import csv
import glob
import gzip
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVENTS = ROOT / "data" / "events"


def _partitions(days: int) -> list[Path]:
    """Newest `days` board_live partitions, compressed or not."""
    found: list[Path] = []
    for pat in ("matched.jsonl", "matched.jsonl.gz"):
        found += [Path(p) for p in glob.glob(str(EVENTS / "date=*" / "venue=board_live" / pat))]
    # By PARTITION DATE, not mtime: a compactor rewriting yesterday's gzip
    # today would otherwise sort it ahead of today's live file.
    found.sort(key=lambda p: p.parent.parent.name, reverse=True)
    return found[:days]


def _rows(paths: list[Path]):
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if not line.startswith('{"at"'):
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    # A partial final line is the normal result of reading the
                    # file a live writer is appending to.
                    continue


def history(player: str, stat: str | None, days: int) -> list[dict]:
    want = player.strip().lower()
    out = []
    for d in _rows(_partitions(days)):
        if (d.get("player") or "").strip().lower() != want:
            continue
        if stat and (d.get("market") or "").strip().lower() != stat.strip().lower():
            continue
        if d.get("secs_to_game") is None:
            continue
        out.append(d)
    # Descending countdown = chronological order, which is how a human reads a
    # line chart: furthest from the game first.
    out.sort(key=lambda d: -d["secs_to_game"])
    return out


def by_game(rows: list[dict]) -> dict[str, list[dict]]:
    """Split observations into one series per game, newest game first.

    The key is the full `pp_start_time`, not its date: an MLB doubleheader puts
    two real games on one date, and a date-only key would silently merge them
    back together -- the exact bug this function exists to prevent, just
    rarer and so harder to notice.
    """
    games: dict[str, list[dict]] = collections.defaultdict(list)
    for d in rows:
        games[d.get("pp_start_time") or "unknown"].append(d)
    for series in games.values():
        series.sort(key=lambda d: -d["secs_to_game"])
    return dict(sorted(games.items(), key=lambda kv: kv[0], reverse=True))


def available(days: int, limit: int = 30) -> list[tuple]:
    seen = collections.Counter()
    for d in _rows(_partitions(days)):
        if d.get("secs_to_game") is None:
            continue
        seen[(d.get("player"), d.get("market"))] += 1
    return seen.most_common(limit)


def _fmt_hrs(secs: int, unit: bool = False) -> str:
    """Hours to game. `unit` for prose; bare for the table, whose header says hrs.

    An in-game observation already reads "LIVE+2h", so the unit is never
    appended twice.
    """
    if secs < 0:
        return f"LIVE+{abs(secs) // 3600}h"
    return f"{secs / 3600:.2f}" + ("h" if unit else "")


def main() -> int:
    ap = argparse.ArgumentParser(description="line movement vs time to game")
    ap.add_argument("--player", help="exact player name, case-insensitive")
    ap.add_argument("--stat", help="market/stat, e.g. Receptions (optional)")
    ap.add_argument("--book", help="one book only, e.g. fanduel -- see the note below")
    ap.add_argument("--game", help="which game, as a start_time or a YYYY-MM-DD prefix. "
                                   "Default: the most recent. Use --games to list them")
    ap.add_argument("--games", action="store_true",
                    help="list this player's games rather than charting one")
    ap.add_argument("--days", type=int, default=3,
                    help="how many archive partitions back to read (default 3)")
    ap.add_argument("--list", action="store_true",
                    help="most-observed player/stat pairs, i.e. what is chartable")
    ap.add_argument("--csv", action="store_true", help="CSV to stdout, for a spreadsheet")
    args = ap.parse_args()

    if args.list:
        rows = available(args.days)
        if not rows:
            print("nothing in the archive carries secs_to_game yet -- it is written "
                  "from 2026-09-18 onward", file=sys.stderr)
            return 1
        print(f"{'player':<26} {'stat':<20} observations")
        for (p, m), n in rows:
            print(f"{str(p)[:26]:<26} {str(m)[:20]:<20} {n:,}")
        return 0

    if not args.player:
        ap.error("--player is required (or use --list)")

    rows = history(args.player, args.stat, args.days)

    # ONE BOOK AT A TIME IS USUALLY WHAT YOU WANT. Seven books quote the same
    # player and they disagree by a point or two at any instant, so a pooled
    # series mixes "the market moved" with "a different book answered" and the
    # movement you are hunting is buried in the difference between them.
    if args.book:
        rows = [r for r in rows if (r.get("book") or "").lower() == args.book.lower()]
    if not rows:
        print(f"no observations for {args.player}"
              + (f" / {args.stat}" if args.stat else "")
              + f" in the last {args.days} partition(s)", file=sys.stderr)
        return 1

    # SPLIT BY GAME BEFORE ANYTHING ELSE IS PRINTED. Everything below this
    # line -- the table, the first/last summary, the CSV -- assumes a single
    # game, and every one of them tells a false story if handed two.
    games = by_game(rows)

    if args.games:
        print(f"{args.player} -- {len(games)} game(s) in the last {args.days} partition(s)\n")
        print(f"  {'game start (pp_start_time)':<32} {'obs':>7}  stats")
        for start, series in games.items():
            stats = ", ".join(sorted({str(r.get("market")) for r in series})[:4])
            print(f"  {start:<32} {len(series):>7,}  {stats}")
        print("\n  chart one with --game <start_time or YYYY-MM-DD>")
        return 0

    if args.game:
        games = {k: v for k, v in games.items() if k.startswith(args.game)}
        if not games:
            print(f"no game matching {args.game!r} -- try --games", file=sys.stderr)
            return 1
        if len(games) > 1:
            print(f"  note: {args.game!r} matches {len(games)} games "
                  f"(a doubleheader?) -- showing the latest.", file=sys.stderr)

    chosen = next(iter(games))
    others = [g for g in games if g != chosen]
    rows = games[chosen]
    if others:
        print(f"  note: {len(games)} games for this player/stat. Showing "
              f"{chosen}; also {', '.join(o[:16] for o in others[:3])}.", file=sys.stderr)
        print("        --games lists them, --game <date> picks one.\n", file=sys.stderr)

    cols = ["hrs_to_game", "pp_line", "book_line", "line_gap", "book",
            "fair_prob_over", "pp_side", "pp_prob_floor", "pp_tier", "pp_flash", "at"]

    def shape(d: dict) -> dict:
        pp, bk = d.get("pp_line"), d.get("book_line")
        return {
            "hrs_to_game": round(d["secs_to_game"] / 3600.0, 3),
            "pp_line": pp,
            "book_line": bk,
            # The number the whole exercise is about: PrizePicks minus the
            # book. Positive means PrizePicks is asking for MORE.
            "line_gap": round(pp - bk, 2) if pp is not None and bk is not None else None,
            "book": d.get("book"),
            "fair_prob_over": d.get("fair_prob_over"),
            "pp_side": d.get("pp_side"),
            "pp_prob_floor": d.get("pp_prob_floor"),
            "pp_tier": d.get("pp_tier"),
            "pp_flash": d.get("pp_flash"),
            "at": d.get("at"),
        }

    if args.csv:
        w = csv.DictWriter(sys.stdout, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        for d in rows:
            w.writerow(shape(d))
        return 0

    books = collections.Counter((r.get("book") or "?") for r in rows)
    if not args.book and len(books) > 1:
        names = ", ".join(f"{b} ({n})" for b, n in books.most_common(4))
        print(f"  note: {len(books)} books pooled -- {names}.", file=sys.stderr)
        print("        add --book <name> to isolate one." + '\n', file=sys.stderr)

    stat_label = args.stat or rows[0].get("market")
    print(f"{args.player} / {stat_label} -- game {chosen} -- {len(rows)} "
          f"observations, {len({r.get('book') for r in rows})} book(s)\n")
    print(f"  {'hrs':>8} {'pp':>7} {'book':>7} {'gap':>6} {'p_over':>7} "
          f"{'side':>6} {'book':<12}")

    # Sampled, not truncated: the first 40 rows of a 300-row series all sit in
    # the same ten minutes and show nothing. An even sample across the whole
    # countdown is what makes movement visible at a glance.
    step = max(1, len(rows) // 25)
    for d in rows[::step]:
        s = shape(d)
        gap = "" if s["line_gap"] is None else f"{s['line_gap']:>6}"
        print(f"  {_fmt_hrs(d['secs_to_game']):>8} {str(s['pp_line']):>7} "
              f"{str(s['book_line']):>7} {gap:>6} {str(s['fair_prob_over']):>7} "
              f"{str(s['pp_side']):>6} {str(s['book'])[:12]:<12}")

    first, last = rows[0], rows[-1]
    print(f"\n  PrizePicks line: {first.get('pp_line')} -> {last.get('pp_line')}")
    print(f"  Book line:       {first.get('book_line')} -> {last.get('book_line')}")
    print(f"  P(over):         {first.get('fair_prob_over')} -> {last.get('fair_prob_over')}")
    print(f"  Window:          {_fmt_hrs(first['secs_to_game'], unit=True)} -> "
          f"{_fmt_hrs(last['secs_to_game'], unit=True)} before game")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
