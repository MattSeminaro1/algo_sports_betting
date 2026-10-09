"""Retire paper entries that can never be graded, and un-retire them.

    python -m run.paper_retire --dry-run
    python -m run.paper_retire
    python -m run.paper_retire --reopen

WHAT THIS IS FOR
----------------
`ungradeable` means "the archive holds no outcome for at least one leg YET", so
shared.paperstore.pending() retries it on every settle pass. That is right:
settle_espn and run/backfill.py widen coverage daily, and an entry buried as a
permanent failure was a real bug once already (see pending()'s docstring -- nine
entries settled at 11:05 before their games had been played).

But a leg recorded before 2026-10-06 carries no `game_date`, and the only thing
that can ever supply one is a `board` row for that player and stat, which the
batch prunes every run. Once the board no longer has the row AND the date window
has closed, every future pass will reach the same answer. Measured 2026-10-07:
22 of 175 entries, retried forever, 43 undatable legs between them.

WHY NOT DELETE THEM
-------------------
by_section reports `grade%` as the share of recorded entries that could be
settled AT ALL, and that number exists to stop an unmeasurable section reading
as a fine one -- the sections the archive cannot see are where the largest
claimed EVs live. Deleting the unsettleable rows drives grade% to 100% by
construction and quietly retires the metric along with the entries. So the rows
stay, in `recorded` and out of the return, and only the pointless retrying
stops.

REVERSIBLE ON PURPOSE
---------------------
--reopen puts every retired entry back to `ungradeable`. If coverage ever
arrives from a direction this did not anticipate -- a board re-import from the
raw snapshots, a new outcome feed, an identity fix -- one command undoes the
whole thing and the next settle pass picks them up. Retiring is a statement
about today's archive, not a verdict about the entry.
"""

from __future__ import annotations

import argparse

from shared import paperstore


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would be retired and write nothing")
    ap.add_argument("--reopen", action="store_true",
                    help="put every retired entry back to ungradeable")
    ap.add_argument("--today", help="override today's date (testing)")
    a = ap.parse_args()

    if a.reopen:
        n = paperstore.reopen_unresolvable()
        print(f"reopened {n} entr{'y' if n == 1 else 'ies'} -> ungradeable")
        return 0

    r = paperstore.retire_unresolvable(today=a.today, dry_run=a.dry_run)
    rows = r["entries"]
    if not rows:
        print("nothing to retire: every ungradeable entry can still become "
              "gradeable (a stampable date, or the window is still open)")
        return 0

    for e in sorted(rows, key=lambda x: (x["slate_date"], x["entry_id"])):
        who = ", ".join(p for p in e["players"] if p)
        print(f"  {e['slate_date']}  #{e['entry_id']:<4} "
              f"{e['source']}/{e['section']:<12} "
              f"{e['undatable_legs']} of {e['n_legs']} legs undatable  {who}")

    print(f"\n{r['retired']} entr{'y' if r['retired'] == 1 else 'ies'} "
          + ("would be retired" if a.dry_run else "retired")
          + " -- kept in the archive and in grade%, no longer retried."
          + ("\n[dry run -- nothing written]" if a.dry_run else
             "\nUndo with: python -m run.paper_retire --reopen"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
