"""Stamp `game_date` onto paper legs recorded before it was captured.

    python -m run.paper_stamp_dates --dry-run
    python -m run.paper_stamp_dates

WHY THESE ENTRIES CANNOT BE GRADED WITHOUT IT
---------------------------------------------
Settlement looks an outcome up by (player, stat, game_date). Every entry written
before 2026-10-06 has no game_date on its legs, so it falls back to the SLATE
date -- the day the entry was recorded -- and the board carries future-week
postings. A Saturday entry routinely holds a Sunday NFL leg whose outcome is
filed under the Sunday, so the lookup asks the wrong day and the entry stays
ungradeable with the answer already in the archive. Measured 2026-10-06: 128 of
177 entries, Sam LaPorta's 8 receptions among them.

shared/paperstore._with_game_date resolves this at RECORD time from `board`,
which is the only moment the date is reliably there -- the batch prunes the
board every run. This script is the one-off for the rows written before that
existed, and it works only because run/backfill.py re-imported those board rows
from the raw snapshots on disk.

WHY IT REFUSES AMBIGUITY
------------------------
A leg names a player, a stat and a line, and nothing else. Where the board shows
that player and stat on exactly ONE date, the date is a fact and is stamped.
Where it shows two or more -- an MLB regular plays almost daily -- there is
nothing in the leg to choose between them, and guessing would put a wrong number
into the one record whose entire value is that it was fixed before the outcome
existed. Those legs are left alone and their entries stay ungradeable, which is
the honest result.

Idempotent: a leg that already carries a game_date is never touched.
"""

from __future__ import annotations

import argparse
import json

from shared import db, paperstore


def board_dates(player: str, stat: str, slate_date: str) -> list[str]:
    """Every distinct date the board shows this player and stat, in the window.

    Reports the full candidate list so this script can say WHY a leg was left
    alone -- ambiguous reads differently from absent, and the two call for
    different follow-up. paperstore.board_game_date is the single definition of
    which window and which refusal rule; it answers only yes-or-no.
    """
    rows = db.connect().execute(
        "SELECT DISTINCT date(start_time) d FROM board "
        "WHERE lower(player) = lower(?) AND lower(stat) = lower(?) "
        "AND start_time IS NOT NULL "
        "AND date(start_time) BETWEEN ? AND date(?, ?)",
        (player, stat, slate_date, slate_date,
         f"+{paperstore.PAPER_DATE_WINDOW_D} day")).fetchall()
    return sorted(r["d"] for r in rows if r["d"])


def stamp(dry_run: bool = False) -> dict:
    con = db.connect()
    rows = con.execute(
        "SELECT entry_id, slate_date, legs_json FROM paper_entries "
        "WHERE status IS NULL OR status = 'ungradeable'").fetchall()

    tally = {"entries": len(rows), "changed": 0, "legs_stamped": 0,
             "already": 0, "ambiguous": 0, "absent": 0,
             "duplicate_skipped": 0}
    updates = []

    for r in rows:
        try:
            legs = json.loads(r["legs_json"])
        except Exception:                           # noqa: BLE001
            continue

        out, touched = [], False
        for leg in legs:
            if leg.get("game_date"):
                tally["already"] += 1
                out.append(leg)
                continue

            dates = board_dates(leg.get("player") or "", leg.get("stat") or "",
                                r["slate_date"])
            if len(dates) == 1:
                out.append(dict(leg, game_date=dates[0]))
                tally["legs_stamped"] += 1
                touched = True
            else:
                tally["ambiguous" if dates else "absent"] += 1
                out.append(leg)

        if touched:
            tally["changed"] += 1
            # sort_keys to match record()'s serialisation, so the unique index
            # keeps deduplicating re-records of the same report.
            updates.append((json.dumps(out, sort_keys=True), r["entry_id"]))

    if updates and not dry_run:
        # ONE AT A TIME, because a stamp can reveal a DUPLICATE. The unique
        # index is (slate_date, source, section, legs_json), and two recordings
        # of the same report differ only in that one carries game_date and the
        # other does not -- stamping the older one makes them identical. That is
        # the index doing its job, so the row is left as it was rather than
        # merged or deleted: it is still a faithful record of what was recorded,
        # and its twin will grade. executemany would have aborted the whole
        # batch on the first one (entry 215, against entry 216).
        with db.write_lock:
            for legs_json, entry_id in updates:
                try:
                    con.execute(
                        "UPDATE paper_entries SET legs_json = ? "
                        "WHERE entry_id = ?", (legs_json, entry_id))
                except Exception:                   # noqa: BLE001
                    tally["duplicate_skipped"] += 1
                    tally["changed"] -= 1
            con.commit()
    return tally


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    t = stamp(dry_run=args.dry_run)
    print(f"{t['entries']} unresolved entries")
    print(f"  entries changed      : {t['changed']}")
    print(f"  legs stamped         : {t['legs_stamped']}")
    print(f"  already had a date   : {t['already']}")
    print(f"  ambiguous (left)     : {t['ambiguous']}")
    print(f"  not on the board     : {t['absent']}")
    if t["duplicate_skipped"]:
        print(f"  left as duplicates   : {t['duplicate_skipped']}")
    if args.dry_run:
        print("\n[dry run -- nothing written]")


if __name__ == "__main__":
    main()
