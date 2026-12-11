"""Merge duplicate team identities onto the one the schedule uses.

    python -m run.merge_teams --dry-run     # show the pairs, change nothing
    python -m run.merge_teams               # merge
    python -m run.merge_teams --league MLB

THE FAILURE THIS REPAIRS
------------------------
shared/identity.py's `link_game` docstring warns about it in the abstract --
"a link that creates is how `mlb:chc` ends up beside `mlb:chicago_cubs`" --
and on 2026-09-22 the `teams` table held 49 rows for MLB's 30 franchises:

    mlb:sf    Giants          <- created from a board row, abbreviation only
    mlb:san_francisco_giants  <- created by run/sync_games.py, from the schedule

The abbreviation rows are older. Before `sync_games` first ran there was no
canonical team to match, so resolving "SF" created one; afterwards the two sat
side by side and nothing noticed, because each is individually correct.

WHY IT COST THE ARCHIVE ITS RESULTS
-----------------------------------
`games` is written only by the schedule, so `home_team_id` is ALWAYS the
name-style id -- 0 of 231 games referenced an abbreviation row. And
`link_game` matches a board row to a game by team id equality:

    WHERE (home_team_id=? AND away_team_id=?) OR (home_team_id=? AND away_team_id=?)

`find_team('MLB', 'SF')` answered `mlb:sf`, which equals no `home_team_id`
that exists, so the row linked to nothing. A game needs BOTH sides to resolve
canonically, and 18 of 30 teams could not, so almost no game linked: on
2026-09-13, 560 of 562 MLB board rows resolved both team AND opponent and
every single one still linked to zero games, out of 17 on the schedule.

Unlinked board rows carry no `game_id`, and `graded_legs` is built on that
join -- so the price history had no result to show. This is upstream of
shared/outcomestore.py, not a grading bug.

WHAT IT WILL NOT DO
-------------------
Merge anything it cannot prove. A duplicate is merged only when its name is
suffix-compatible with EXACTLY ONE canonical team -- "Cubs" into "chicago
cubs". Zero matches or two are left alone and reported, because a wrong merge
welds two franchises together and no later pass can tell them apart again.

`mlb:sdsf` is the real example of a row to leave: the board once carried a
malformed team string "SD/SF", which is not a team and must not become one.

CANONICAL MEANS "THE SCHEDULE USES IT", not "the id looks nicer". A league
with no rows in `games` has nothing to merge INTO, so it is skipped entirely
rather than guessed at.

IDEMPOTENT. A second run finds no duplicates and does nothing.
"""

from __future__ import annotations

import argparse
import time

from shared import db
from shared.identity import norm_words, suffix_compatible


def _canonical_ids(con, league: str) -> set[str]:
    """Team ids the schedule actually references, for one league."""
    rows = con.execute(
        "SELECT DISTINCT home_team_id AS t FROM games WHERE league=? "
        "UNION SELECT DISTINCT away_team_id FROM games WHERE league=?",
        (league, league)).fetchall()
    return {r["t"] for r in rows if r["t"]}


def _words(row) -> list[str]:
    return norm_words(row["name_norm"] or row["name"] or "")


def plan(league: str) -> tuple[list[tuple], list[tuple]]:
    """(merges, skipped) for one league. Pure -- writes nothing."""
    con = db.connect()
    canonical = _canonical_ids(con, league)
    if not canonical:
        return [], []

    teams = con.execute("SELECT * FROM teams WHERE league=?",
                        (league,)).fetchall()
    canon = [t for t in teams if t["team_id"] in canonical]

    merges, skipped = [], []
    for dup in teams:
        if dup["team_id"] in canonical:
            continue
        w = _words(dup)
        hits = [c["team_id"] for c in canon
                if w and suffix_compatible(w, _words(c))]
        if len(hits) == 1:
            merges.append((dup["team_id"], hits[0], dup["name"],
                           dup["abbr_key"]))
        else:
            skipped.append((dup["team_id"], dup["name"], hits))

    extra, extra_skipped = _same_name_pairs(con, league, teams)
    return merges + extra, skipped + extra_skipped


def _players_on(con, team_id: str) -> int:
    return con.execute("SELECT COUNT(*) c FROM players WHERE team_id=?",
                       (team_id,)).fetchone()["c"]


def _games_on(con, team_id: str) -> int:
    return con.execute(
        "SELECT COUNT(*) c FROM games WHERE home_team_id=? OR away_team_id=?",
        (team_id, team_id)).fetchone()["c"]


def _same_name_pairs(con, league: str, teams) -> tuple[list, list]:
    """Rows sharing one `name_norm` where BOTH are referenced by the schedule.

    THE CASE THE ORIGINAL RULE COULD NOT SEE. `plan` above defines a duplicate
    as "not referenced by `games`", which was exactly right for MLB: the
    schedule used one id and the abbreviation rows used another. College
    football grew THREE naming conventions instead of two -- nickname buckets
    (`cfb:tigers`), abbreviations (`cfb:clem`) and full names
    (`cfb:clemson_tigers`) -- and ParlayAPI and ESPN between them put several
    of each into `games`. So both halves looked canonical and nothing merged:
    the run reported "CFB: 0 duplicate(s)" while 28 rows covered 14 schools.

    ONE SIDE MUST HOLD NO PLAYERS, and that is the entire safety rule.

    A bare nickname is not a duplicate of a school, it is a BUCKET that
    collected every school sharing that nickname. Measured on the live
    database by asking what abbreviation each bucket's players carry on the
    board:

        cfb:tigers   ("Clemson Tigers")  LSU 13, AUB 11, MIZZ 10, CLEM 6
        cfb:huskies  ("N. Illinois")     WASH 12, CONN 12, NIU 11
        cfb:rebels   ("Ole Miss")        UNLV 10, MISS 8
        cfb:wildcats ("Northwestern")    ARIZ 17, KSU 12, UK 6, NW 4

    Merging `cfb:tigers` into Clemson would weld four schools into one, and
    nothing downstream could ever separate them again. A row holding ZERO
    players cannot be such a bucket -- there is nothing in it to be wrong
    about -- so that is the only case this merges. Five CFB pairs fail the
    test and are reported instead; they need splitting per player, which is a
    different operation and not this one.
    """
    by_name: dict[str, list] = {}
    for t in teams:
        if t["name_norm"]:
            by_name.setdefault(t["name_norm"], []).append(t)

    merges, skipped = [], []
    for name, rows in sorted(by_name.items()):
        if len(rows) < 2:
            continue
        counts = {r["team_id"]: _players_on(con, r["team_id"]) for r in rows}
        empties = [r for r in rows if counts[r["team_id"]] == 0]
        if not empties or len(empties) == len(rows) and len(rows) > 2:
            skipped.append((
                " / ".join(r["team_id"] for r in rows), name,
                [f"{tid}:{n} players" for tid, n in counts.items()]))
            continue

        # THE SURVIVOR IS THE ONE THE SCHEDULE LEANS ON. Both are referenced,
        # so "referenced at all" cannot decide it; the count can. Ties break
        # toward the row holding players, then toward the longer id, which is
        # the full-name form ESPN and ParlayAPI write and the one a human
        # reading a game_id can identify.
        survivor = max(
            rows,
            key=lambda r: (_games_on(con, r["team_id"]),
                           counts[r["team_id"]], len(r["team_id"])))
        for r in rows:
            if r["team_id"] == survivor["team_id"]:
                continue
            merges.append((r["team_id"], survivor["team_id"], r["name"],
                           r["abbr_key"]))
    return merges, skipped


def apply_merges(merges: list[tuple]) -> dict:
    """Repoint every reference, then drop the duplicate rows."""
    con = db.connect()
    counts = {"teams": 0, "team_alias": 0, "players": 0, "games": 0}

    with db.write_lock:
        for dup_id, keep_id, _name, abbr in merges:
            # UPDATE OR REPLACE: team_alias is keyed (source, league,
            # source_key), so a source that had learned BOTH ids -- which is
            # exactly how the split happened -- already has a row pointing at
            # the canonical team. A plain UPDATE would hit that primary key
            # and abort the whole merge.
            cur = con.execute(
                "UPDATE OR REPLACE team_alias SET team_id=? WHERE team_id=?",
                (keep_id, dup_id))
            counts["team_alias"] += cur.rowcount

            cur = con.execute(
                "UPDATE players SET team_id=? WHERE team_id=?",
                (keep_id, dup_id))
            counts["players"] += cur.rowcount

            # GAMES TOO, WHICH THE MLB PASS NEVER NEEDED. There, a duplicate
            # was by definition absent from `games`, so there was nothing to
            # repoint. In CFB both halves are scheduled, so deleting the row
            # without this would leave fixtures pointing at a team that no
            # longer exists -- and identity.link_game matches on team id, so
            # every board row for those games would stop linking.
            for col in ("home_team_id", "away_team_id"):
                cur = con.execute(
                    f"UPDATE games SET {col}=? WHERE {col}=?",
                    (keep_id, dup_id))
                counts["games"] += cur.rowcount

            # CARRY THE ABBREVIATION ACROSS, or the merge undoes itself. The
            # canonical row came from a schedule that supplies full names and
            # no abbreviation, so without this the next "SF" resolves to
            # nothing, `resolve_team` creates `mlb:sf` again, and the split is
            # back. Only filled when absent -- never overwrite a known one.
            if abbr:
                con.execute(
                    "UPDATE teams SET abbr_key=? WHERE team_id=? "
                    "AND (abbr_key IS NULL OR abbr_key='')",
                    (abbr, keep_id))

            cur = con.execute("DELETE FROM teams WHERE team_id=?", (dup_id,))
            counts["teams"] += cur.rowcount

        con.commit()
    return counts


def run(league: str | None = None, dry_run: bool = False) -> dict:
    con = db.connect()
    leagues = ([league.upper()] if league else
               [r["league"] for r in con.execute(
                   "SELECT DISTINCT league FROM games ORDER BY league")])

    total = {"teams": 0, "team_alias": 0, "players": 0, "games": 0}
    for lg in leagues:
        merges, skipped = plan(lg)
        print(f"{lg}: {len(merges)} duplicate(s) to merge, "
              f"{len(skipped)} left alone")
        for dup_id, keep_id, name, abbr in merges:
            print(f"    {dup_id:24} ({str(name)[:14]:14} {str(abbr):5}) "
                  f"-> {keep_id}")
        for dup_id, name, hits in skipped:
            why = "no canonical match" if not hits else f"ambiguous: {hits}"
            print(f"    {dup_id:24} ({str(name)[:14]:14}) LEFT ALONE -- {why}")

        if merges and not dry_run:
            counts = apply_merges(merges)
            for k in total:
                total[k] += counts[k]

    if dry_run:
        print("\ndry run -- nothing written")
    else:
        print(f"\nmerged: {total['teams']} team row(s) removed, "
              f"{total['team_alias']} alias(es), {total['players']} "
              f"player(s) and {total['games']} game slot(s) repointed")
    return total


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--league", help="only this league (default: every "
                                     "league with a schedule)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    from shared import runlog

    if args.dry_run:
        run(args.league, dry_run=True)
        return 0

    with runlog.track("merge_teams") as rec:
        counts = run(args.league, dry_run=False)
        rec.update(**counts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
