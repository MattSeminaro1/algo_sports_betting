"""CLI: scrape the PrizePicks board and save raw + normalized output.

Usage:
    python -m batch_pickem.scrape                  # full board (opens a Chrome window)
    python -m batch_pickem.scrape --leagues NBA MLB

A visible Chrome window is required: PrizePicks' bot protection serves a
captcha to headless browsers. The window closes itself when the scrape ends.
"""

from __future__ import annotations

import argparse
import csv
import json
import time
from collections import Counter
from pathlib import Path

from batch_pickem.parse import normalize_snapshot
from batch_pickem.prizepicks import PrizePicksScraper

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def save(snapshot, rows: list[dict]) -> None:
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(snapshot.fetched_at))
    raw_dir = DATA_DIR / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    raw_path = raw_dir / f"pp_board_{stamp}.json"
    raw_path.write_text(
        json.dumps(
            {
                "fetched_at": snapshot.fetched_at,
                "leagues": snapshot.leagues,
                "responses": snapshot.responses,
            }
        ),
        encoding="utf-8",
    )

    jsonl_path = DATA_DIR / "board_latest.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")

    csv_path = DATA_DIR / "board_latest.csv"
    if rows:
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

    print(f"\nSaved raw snapshot -> {raw_path}")
    print(f"Saved {len(rows)} rows -> {jsonl_path} and {csv_path}")

    # Also load into the board store, which is what the live UI reads. The
    # JSONL stays: it is the daily archive and what settle_board grades
    # against. The store is the query surface -- an indexed lookup rather than
    # a 17MB parse on every leg.
    try:
        from shared.boardstore import prune, upsert
        n = upsert(rows, source="scrape")
        gone = prune()
        print(f"Loaded {n} rows into the board store"
              + (f"; pruned {gone} stale" if gone else ""))
    except Exception as e:  # noqa: BLE001 -- the scrape's output is already safe
        print(f"board store load failed ({type(e).__name__}: {e}); "
              f"the JSONL is written and the UI will fall back to it")


def summarize(rows: list[dict]) -> None:
    by_league = Counter(r["league"] for r in rows)
    by_tier = Counter(r["tier"] for r in rows)
    discounted = sum(1 for r in rows if r["is_discounted"])
    print(f"\nBoard summary: {len(rows)} projections")
    print("  By league:", dict(by_league.most_common()))
    print("  By tier:  ", dict(by_tier))
    print(f"  Discounted/promo lines: {discounted}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Scrape the PrizePicks board")
    ap.add_argument(
        "--headless",
        action="store_true",
        help="try headless (currently draws a captcha; headed is the working mode)",
    )
    ap.add_argument("--leagues", nargs="*", help="league names to include (e.g. NBA MLB)")
    args = ap.parse_args()

    league_filter = set(args.leagues) if args.leagues else None

    print("Launching browser and passing bot check...")
    with PrizePicksScraper(headless=args.headless) as scraper:
        scraper.warm_up()
        print("Bot check passed. Fetching board:")
        snapshot = scraper.scrape_board(league_filter)

    rows = normalize_snapshot(snapshot)
    summarize(rows)
    save(snapshot, rows)


if __name__ == "__main__":
    main()
