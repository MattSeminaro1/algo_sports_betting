"""Stable ids for teams, games and players, resolved once on write.

WHY THIS EXISTS
---------------
Three systems name the same human three ways. `name_key()` normalises those
strings, but a normalised string is not an identity: it is a lossy hash that
different people can share. MLB has carried two Will Smiths at once (a Dodgers
catcher and a left-handed reliever), and both normalise to `will smith`. Any
join on that key silently mixes them, and a backtest built on it reports a
number that is not wrong in an obvious way.

The fix is the standard one: resolve source-specific identifiers to an internal
id ONCE, at write time, and store the internal id. Read paths then join on a
key that is exact by construction and never fuzzy-match at query time.

    resolve_player("parlayapi", "Ronald Acuna Jr.", "MLB", team="ATL")
      -> "mlb:ronald_acuna"

A later call from another source with a different spelling returns the same id,
because the alias table remembers the mapping rather than re-deriving it.

AMBIGUITY IS RECORDED, NOT GUESSED
----------------------------------
When a name matches two known players and the team does not separate them, the
resolver returns None and writes a row to `identity_conflicts`. It does NOT
pick the closest. A wrong link here is invisible downstream and permanent:
every quote, line and outcome filed under it is corrupted, and no later
analysis can tell. A missing link is merely a gap, which the conflicts table
makes visible and a human (or the coverage agent) can resolve with
`split_player`.

This is also why `similarity()` in shared/names.py is not used here. Fuzzy
matching is right for a report you read; it is wrong for a key you store.

TEAMS ARE LEARNED, NOT HARDCODED
--------------------------------
Sources say "CHC", "Chicago Cubs" and "Cubs" for one team, and no rule derives
"CHC" from "Chicago Cubs" -- abbreviations are a league convention, not a
function of the name. A hardcoded table per league would be 24 tables to write
and maintain.

It is unnecessary: every PrizePicks board row carries BOTH `player_team`
("NYM") and `player_team_name` ("Mets"), so the pairing arrives in the data.
`resolve_team` records whichever signals it is given and matches on either, so
the first scrape seeds the crosswalk and books that only say "New York Mets"
land on the same team as PrizePicks' "NYM".

IDS ARE READABLE ON PURPOSE
---------------------------
`mlb:ronald_acuna`, `mlb:2026-09-03:marlins@cubs`. Every join result, log line
and conflict row gets eyeballed during development, and an opaque UUID turns
each of those into a second query. Uniqueness comes from a `#2` suffix on
collision, which is rare and visible when it happens.
"""

from __future__ import annotations

import datetime
import json
import re
import time

from shared import db
from shared.names import name_key

_SCHEMA = """
CREATE TABLE IF NOT EXISTS teams(
    team_id   TEXT PRIMARY KEY,
    league    TEXT NOT NULL,
    name      TEXT,                   -- best full name seen
    abbr_key  TEXT,                   -- 'chc'
    name_norm TEXT,                   -- 'chicago white sox' -- the LONGEST
                                      -- name seen, matched by word suffix
    ingest_ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_teams_abbr ON teams(league, abbr_key);
CREATE INDEX IF NOT EXISTS ix_teams_norm ON teams(league, name_norm);

CREATE TABLE IF NOT EXISTS team_alias(
    source     TEXT NOT NULL,
    league     TEXT NOT NULL,
    source_key TEXT NOT NULL,
    team_id    TEXT NOT NULL,
    ingest_ts  REAL NOT NULL,
    PRIMARY KEY(source, league, source_key)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS games(
    game_id       TEXT PRIMARY KEY,
    league        TEXT NOT NULL,
    commence_time TEXT NOT NULL,      -- ISO8601 UTC
    home_team_id  TEXT,
    away_team_id  TEXT,
    status        TEXT,               -- scheduled | final
    ingest_ts     REAL NOT NULL
);
-- Resolution scans by league and matchup, then compares start times.
CREATE INDEX IF NOT EXISTS ix_games_match
    ON games(league, home_team_id, away_team_id);
CREATE INDEX IF NOT EXISTS ix_games_time ON games(commence_time);

CREATE TABLE IF NOT EXISTS game_alias(
    source    TEXT NOT NULL,
    source_id TEXT NOT NULL,
    game_id   TEXT NOT NULL,
    ingest_ts REAL NOT NULL,
    PRIMARY KEY(source, source_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_game_alias_game ON game_alias(game_id);

CREATE TABLE IF NOT EXISTS players(
    player_id TEXT PRIMARY KEY,
    name      TEXT,                   -- best display spelling seen
    name_key  TEXT NOT NULL,
    league    TEXT NOT NULL,
    team_id   TEXT,                   -- LAST SEEN team. Players are traded, so
                                      -- this is an attribute of the observation
                                      -- and never part of the identity.
    ingest_ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_players_key ON players(league, name_key);

CREATE TABLE IF NOT EXISTS player_alias(
    source     TEXT NOT NULL,
    league     TEXT NOT NULL,         -- in the key: 'Josh Allen' is two people
                                      -- across MLB and NFL, and a source that
                                      -- has no ids keys on the name alone
    source_key TEXT NOT NULL,         -- the source's own id when it has one,
                                      -- else name_key(its spelling)
    player_id  TEXT NOT NULL,
    name       TEXT,                  -- the exact string this source used
    ingest_ts  REAL NOT NULL,
    PRIMARY KEY(source, league, source_key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_player_alias_player ON player_alias(player_id);

-- The queue of things that could not be resolved without guessing. Anything
-- here is a gap in the archive; nothing here has been written into a fact
-- table under a wrong id.
CREATE TABLE IF NOT EXISTS identity_conflicts(
    kind       TEXT NOT NULL,         -- player | game
    source     TEXT NOT NULL,
    source_key TEXT NOT NULL,
    name       TEXT,
    league     TEXT,
    team       TEXT,
    candidates TEXT,                  -- JSON array of the ids it could be
    seen       INTEGER NOT NULL,
    first_ts   REAL NOT NULL,
    last_ts    REAL NOT NULL,
    PRIMARY KEY(kind, source, source_key)
) WITHOUT ROWID;
"""

def _migrate_teams() -> bool:
    """Rebuild the identity tables if they predate word-suffix team matching.

    The first version keyed teams on the last word of the name, which merged
    the Red Sox and the White Sox into one team and produced 29 MLB teams.
    Every row in these four tables is DERIVED -- re-running any adapter
    recreates it -- so a rebuild is the honest repair; patching the merged rows
    in place would leave the game ids that were minted from them wrong.

    Outcomes are keyed on those game ids, so they are cleared too and must be
    re-derived (`python -m run.settle_outcomes --days N`). Losing them costs
    one command against a cached API; keeping them would leave rows pointing at
    games that no longer exist.

    Must run BEFORE the schema is registered: the new index names name_norm, so
    applying the schema against the old table fails outright.
    """
    con = db.connect()
    cols = {r["name"] for r in con.execute("PRAGMA table_info(teams)")}
    if not cols or "name_norm" in cols:
        return False
    with db.write_lock:
        for t in ("team_alias", "teams", "game_alias", "games"):
            con.execute(f"DROP TABLE IF EXISTS {t}")
        if con.execute("SELECT name FROM sqlite_master WHERE type='table' "
                       "AND name='outcomes'").fetchone():
            con.execute("DELETE FROM outcomes")
        con.commit()
    print("identity: rebuilt team/game tables for word-suffix matching; "
          "re-run the settlement adapters to repopulate outcomes")
    return True


_migrate_teams()      # drops the stale tables, if any
db.register(_SCHEMA)  # then recreates them in the current shape

# How far apart two sources' start times for the SAME game may be.
#
# Small on purpose. Matching compares TIMESTAMPS, not date strings, so it is
# already timezone- and rollover-proof, and feeds disagree only by minutes
# (scheduled vs actual first pitch). The binding constraint is the other
# direction: an MLB doubleheader's two games sit ~4h apart and must not merge.
# A game postponed by more than this mints a second id, which is the safe
# failure -- a gap you can see rather than a merge you cannot.
GAME_MATCH_WINDOW_H = 3.0
# game_for_team: how close a row's own start time must be to a games
# row's kickoff to pick it out of several on the same date.
START_MATCH_S = 30 * 60

# A BRACKET SLOT, NOT A TEAM. A postseason schedule is published before anyone
# knows who is in it, so the MLB Stats API lists "AL Wild Card #2 at New York
# Yankees" and these become rows in `teams` like any other side.
#
# WHAT THAT COST, measured 2026-10-06: graded_legs holds 6,960 MLB rows on
# 2026-09-27 and ZERO after. The board names both real teams, link_game matches
# on team ids, and the games it was matching against were still recorded as
# seeds -- so 1,824 MLB board rows carrying both ids matched on player and stat
# 43,461 times and were lost on game_id alone. Every MLB prop from the wild card
# round onward was ungradeable, which is most of the paper archive.
#
# DELIBERATELY NARROW, and "Wildcard" is the reason: it is a real CS2 team AND a
# real R6 team. A looser `wild card` would have let a live esports fixture have
# its teams overwritten by this, which is far worse than the bug being fixed.
# Every pattern here needs a seed number, a bracket pairing, or an explicit
# higher/lower -- verified against all 5,462 rows in `teams`, where it matches
# exactly the 17 MLB bracket slots and nothing else.
# TWO FAMILIES. The bracket names a slot by seed ("AL Wild Card #2") and also by
# the series that will fill it ("HOU/CWS" -- the winner of Houston vs the White
# Sox). Both arrive as teams; there are 24 of them in `teams` today.
#
# The slash family is matched CASE-SENSITIVELY and anchored, which is why the
# case-insensitivity below is scoped rather than applied to the whole pattern:
# it must catch "NYY/BOS" without reaching a club whose name merely contains a
# slash in lower case.
_PLACEHOLDER_TEAM = re.compile(
    r"(?i:#?\d+\s*seed\b"             # "AL #3 Seed"
    r"|\b(?:higher|lower)\s+seed\b"   # "AL Lower Seed", "... League Champion"
    r"|\bwild\s*card\s*#?\d"          # "AL Wild Card #2", not CS2's "Wildcard"
    r"|\b\d+\s*/\s*\d+\s+winner\b"    # "AL 3/6 Winner"
    r"|\btbd\b)"
    r"|^[A-Z]{2,4}\s*/\s*[A-Z]{2,4}$")  # "HOU/CWS", "SD/CHC"


def is_placeholder_team(team_id: str | None) -> bool:
    """Is this `teams` row a bracket slot rather than a club?"""
    if not team_id:
        return False
    row = db.connect().execute(
        "SELECT name FROM teams WHERE team_id = ?", (team_id,)).fetchone()
    if not row:
        return False
    return bool(_PLACEHOLDER_TEAM.search(row["name"] or ""))

_ID_SAFE = re.compile(r"[^a-z0-9]+")


def _slug(s: str) -> str:
    return _ID_SAFE.sub("_", (s or "").lower()).strip("_")


def abbr_key(abbr: str | None) -> str:
    """'CHC' -> 'chc'. Empty when it does not look like an abbreviation."""
    s = _ID_SAFE.sub("", (abbr or "").lower())
    return s if 1 <= len(s) <= 4 else ""


def norm_words(name: str | None) -> list[str]:
    """'Chicago White Sox' -> ['chicago', 'white', 'sox']."""
    return _ID_SAFE.sub(" ", (name or "").lower()).split()


def suffix_compatible(a: list[str], b: list[str]) -> bool:
    """True when one name is the other with a city prefix dropped.

    Matching on the LAST WORD alone was the first version of this, and it
    merged the Boston Red Sox into the Chicago White Sox -- 29 MLB teams in a
    30-team league, discovered only because a game id came out as
    `mariners@sox`. Both end in "sox"; nothing about that is unusual, and
    nothing downstream would have noticed.

    Comparing the shared suffix word-for-word keeps every real pairing --
    "Cubs" -> "Chicago Cubs", "White Sox" -> "Chicago White Sox" -- while
    "red sox" and "white sox" now differ at the word that distinguishes them.
    """
    n = min(len(a), len(b))
    return n > 0 and a[-n:] == b[-n:]


# COLLEGE NAMES BREAK THE SUFFIX RULE, measured 2026-10-15: 45 CFB team ids
# held more than one school's abbreviation -- `cfb:tigers` was Auburn, Clemson,
# LSU, Memphis and Missouri; `cfb:wildcats` six schools -- because a feed's
# mascot-only "Tigers" suffix-matches whichever Tigers school arrived first,
# and "Kentucky" matches "Eastern Kentucky". A city prefix is droppable in the
# pros; in college the leading word IS the school. Two rules, forward only
# (existing welds need a reviewed repair, see FINDINGS §9):
#   * an abbreviation that disagrees with the candidate's own is a different
#     school, not a new spelling -- "MIZZ" never joins a team keyed "clem";
#   * the longer name may not differ by a leading directional word.
_COLLEGE = {"CFB", "CBB", "WCBB", "NCAAB", "NCAAF", "NCAAW"}
_DIRECTIONS = {"east", "eastern", "west", "western", "north", "northern",
               "south", "southern", "central", "middle", "northeast",
               "northwest", "southeast", "southwest", "northeastern",
               "southeastern", "northwestern", "southwestern"}


def _is_college(league: str) -> bool:
    lg = (league or "").upper()
    return any(lg == c or (lg.startswith(c) and lg[len(c):len(c) + 1].isdigit())
               for c in _COLLEGE)


def _college_compatible(a: list[str], b: list[str], ak: str,
                        cand_ak: str | None) -> bool:
    if ak and cand_ak and ak != cand_ak:
        return False
    n = min(len(a), len(b))
    longer = a if len(a) > len(b) else b
    return not (len(longer) > n and longer[-n - 1] in _DIRECTIONS)


def _iso(ts) -> str:
    """Accept a datetime, epoch float, or ISO string; return ISO8601 UTC."""
    if isinstance(ts, datetime.datetime):
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=datetime.timezone.utc)
        return ts.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(ts, (int, float)):
        return datetime.datetime.fromtimestamp(
            ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return str(ts or "")


def _epoch(iso: str) -> float | None:
    if not iso:
        return None
    try:
        return datetime.datetime.fromisoformat(
            iso.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def _like_escape(s: str) -> str:
    """SQLite LIKE treats _ and % as wildcards, and these ids are full of _."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _unique_id(con, table: str, col: str, base: str) -> str:
    """`base`, or `base#2`, `base#3`... when it is already taken."""
    taken = {r[0] for r in con.execute(
        f"SELECT {col} FROM {table} WHERE {col}=? OR {col} LIKE ? ESCAPE '\\'",
        (base, _like_escape(base) + "#%"))}
    if base not in taken:
        return base
    n = 2
    while f"{base}#{n}" in taken:
        n += 1
    return f"{base}#{n}"


def _record_conflict(con, kind: str, source: str, source_key: str,
                     name: str, league: str, team: str,
                     candidates: list[str]) -> None:
    now = time.time()
    con.execute(
        """INSERT INTO identity_conflicts VALUES(?,?,?,?,?,?,?,1,?,?)
           ON CONFLICT(kind, source, source_key) DO UPDATE SET
             seen = seen + 1, last_ts = excluded.last_ts,
             candidates = excluded.candidates""",
        (kind, source, source_key, name, league, team,
         json.dumps(sorted(candidates)), now, now))


# ---------- teams ----------

def resolve_team(source: str, league: str, name: str | None = None,
                 abbr: str | None = None) -> str | None:
    """Internal team_id. Pass whatever the source gives -- name, abbr, or both.

    Passing both is what teaches the crosswalk: a PrizePicks row carrying
    ("Mets", "NYM") links a book's "New York Mets" to PrizePicks' "NYM"
    forever after.
    """
    league = (league or "").strip().upper()
    ak, words = abbr_key(abbr), norm_words(name)
    # A source with one team field hands us either a nickname ("Cubs") or an
    # abbreviation ("CHC"), and nothing in the string reliably says which:
    # both are one short token. So we do not guess -- the lookup below tries
    # it as a name first and as an abbreviation second.
    #
    # The guess used to be `len(_ID_SAFE.sub("", name)) <= 4`, measured before
    # lowercasing, so the pattern ate the capitals: "Red Sox" became "edox",
    # four characters, and was read as an abbreviation. It then matched nothing
    # and resolved to None.
    maybe_abbr = words[0] if (not ak and not abbr and len(words) == 1
                              and len(words[0]) <= 4) else ""
    if not league or (not ak and not words):
        return None

    con = db.connect()
    key = ak or " ".join(words)
    with db.write_lock:
        hit = con.execute(
            """SELECT team_id FROM team_alias
               WHERE source=? AND league=? AND source_key=?""",
            (source, league, key)).fetchone()
        if hit:
            tid = hit["team_id"]
            _learn_team(con, tid, name, ak, words)
            con.commit()
            return tid

        tid, ambiguous = _match_team(con, league, ak, words, maybe_abbr)
        if ambiguous:
            # Genuinely ambiguous -- a bare "Sox" against two Sox teams.
            # Same rule as players: record it, never pick one.
            _record_conflict(con, "team", source, key, name or "", league,
                             "", ambiguous)
            con.commit()
            return None

        if tid is not None:
            _learn_team(con, tid, name, ak, words)
        else:
            tid = _unique_id(con, "teams", "team_id",
                             f"{league.lower()}:{_slug(' '.join(words) or ak)}")
            con.execute("INSERT INTO teams VALUES(?,?,?,?,?,?)",
                        (tid, league, name, ak or None,
                         " ".join(words) or None, time.time()))

        con.execute("INSERT OR REPLACE INTO team_alias VALUES(?,?,?,?,?)",
                    (source, league, key, tid, time.time()))
        con.commit()
    return tid


def _match_team(con, league: str, ak: str, words: list[str],
                maybe_abbr: str = "",
                skip_placeholders: bool = False) -> tuple[str | None, list[str]]:
    """(team_id, ambiguous_candidates). Pure lookup -- creates nothing.

    `skip_placeholders` drops bracket slots from every candidate set, which is
    what find_team wants and resolve_team must not have -- the schedule names
    those slots legitimately and has to keep reusing the same row.

    IT HAS TO FILTER HERE, not after the fact. The word-suffix step below finds
    "CWS/CLE" for the bare token "cle" (name_norm "cws cle"), and returning it
    for the caller to discard would answer None for Cleveland rather than
    falling through to the abbreviation step that finds the Guardians.
    """
    def keep(tid):
        return bool(tid) and not (skip_placeholders and is_placeholder_team(tid))

    if ak:
        row = con.execute(
            "SELECT team_id FROM teams WHERE league=? AND abbr_key=?",
            (league, ak)).fetchone()
        if row and keep(row["team_id"]):
            return row["team_id"], []

    if words:
        # Word-suffix rather than an indexed equality: "White Sox" has to find
        # "Chicago White Sox" without also finding "Boston Red Sox". A league
        # is tens of teams, so the scan is free.
        college = _is_college(league)
        hits = [r["team_id"] for r in con.execute(
            "SELECT team_id, name_norm, abbr_key FROM teams WHERE league=?",
            (league,))
            if suffix_compatible(words, norm_words(r["name_norm"]))
            and (not college
                 or _college_compatible(words, norm_words(r["name_norm"]),
                                        ak, r["abbr_key"]))]
        hits = [t for t in hits if keep(t)]
        if len(hits) > 1:
            return None, hits
        if hits:
            return hits[0], []

    if maybe_abbr:
        # It read as a name and matched nothing; try it as an abbreviation.
        # "CHC" only finds Chicago once some source has supplied the
        # abbreviation alongside the full name -- which a PrizePicks row,
        # carrying player_team AND player_team_name, does on every scrape.
        row = con.execute(
            "SELECT team_id FROM teams WHERE league=? AND abbr_key=?",
            (league, maybe_abbr)).fetchone()
        if row and keep(row["team_id"]):
            return row["team_id"], []

    return None, []


def find_team(league: str, name: str | None = None,
              abbr: str | None = None) -> str | None:
    """The team this name/abbr refers to, or None. NEVER creates.

    For callers that must not invent anything -- link_game above. Letting a
    link create a team is how you end up with `mlb:chc` sitting beside
    `mlb:chicago_cubs`: one real franchise, two ids, and every join silently
    splitting between them.
    """
    league = (league or "").strip().upper()
    ak, words = abbr_key(abbr), norm_words(name)
    maybe_abbr = words[0] if (not ak and not abbr and len(words) == 1
                              and len(words[0]) <= 4) else ""
    if not league or (not ak and not words):
        return None
    tid, _ambiguous = _match_team(db.connect(), league, ak, words, maybe_abbr,
                                  skip_placeholders=True)

    # NEVER A BRACKET SLOT, and this was corrupting real teams rather than
    # merely failing to find them. "CWS/CLE" has name_norm "cws cle", so a board
    # row carrying the bare abbreviation CLE matched that placeholder on the
    # token -- which outranks the abbr_key route that would have found
    # mlb:cleveland_guardians. Measured 2026-10-06: CLE, CWS, PHI, CHC and BOS,
    # 5 of 12 real MLB abbreviations checked, all resolved to a series
    # placeholder, so every Guardians, Cubs, Phillies, White Sox and Red Sox
    # board row in the postseason linked to the wrong thing or to nothing.
    #
    # Returning None drops the match so the real team is found instead -- the
    # placeholder is only ever a stand-in, and nothing a source names by its
    # actual club should resolve to one. resolve_team is deliberately NOT
    # changed: the schedule does legitimately name these slots, and it must
    # keep reusing the existing row rather than minting a duplicate each sync.
    return tid


def _learn_team(con, team_id: str, name, ak: str, words: list[str]) -> None:
    """Fill in signals we did not have before.

    name_norm keeps the LONGEST compatible name seen, so a team first met as
    "White Sox" becomes "chicago white sox" once the full name arrives -- which
    is what keeps it distinguishable from the Red Sox afterwards.
    """
    row = con.execute("SELECT * FROM teams WHERE team_id=?",
                      (team_id,)).fetchone()
    if row is None:
        return
    sets, args = [], []
    if ak and not row["abbr_key"]:
        sets.append("abbr_key=?")
        args.append(ak)
    if words and len(words) > len(norm_words(row["name_norm"])):
        sets.append("name_norm=?")
        args.append(" ".join(words))
    if name and (not row["name"] or len(name) > len(row["name"])):
        sets.append("name=?")
        args.append(name)
    if sets:
        con.execute(f"UPDATE teams SET {', '.join(sets)} WHERE team_id=?",
                    (*args, team_id))


# ---------- games ----------

def resolve_game(source: str, source_id: str | None, league: str,
                 commence_time, home_team: str, away_team: str,
                 home_abbr: str | None = None, away_abbr: str | None = None,
                 status: str | None = None) -> str | None:
    """Internal game_id for one source's view of a game. Creates on first sight.

    `source_id` is the source's own identifier when it has one -- PrizePicks
    projections carry `game_id`, ParlayAPI carries an event id, MLB carries a
    gamePk -- and passing it makes every later call a single indexed lookup.
    Without one the teams and start time do the work.
    """
    league = (league or "").strip().upper()
    iso = _iso(commence_time)
    home_id = resolve_team(source, league, home_team, home_abbr)
    away_id = resolve_team(source, league, away_team, away_abbr)
    if not league or not iso or not home_id or not away_id:
        return None

    con = db.connect()
    key = str(source_id) if source_id is not None else f"{away_id}@{home_id}:{iso}"
    with db.write_lock:
        hit = con.execute(
            "SELECT game_id FROM game_alias WHERE source=? AND source_id=?",
            (source, key)).fetchone()
        if hit:
            if status:
                con.execute("UPDATE games SET status=? WHERE game_id=?",
                            (status, hit["game_id"]))
            # A BRACKET SLOT BECOMING A TEAM, which this branch used to ignore.
            #
            # `source_id` is stable -- MLB's gamePk 849849 is the same identifier
            # before and after anyone knows who is playing -- so once a game was
            # first seen as "AL Wild Card #3 at AL #3 Seed" every later sync hit
            # this alias, refreshed `status`, and returned. The team ids were
            # never corrected, so the game stayed a pair of seeds forever while
            # the board named the Astros and the White Sox, and link_game (which
            # matches on team ids) could never join the two. That is why MLB
            # grading stopped dead after 2026-09-27.
            #
            # Updated IN PLACE on purpose: the game_id is what `outcomes` and
            # `graded_legs` already reference, so re-pointing those rows is a
            # migration while correcting the teams is a field update. Orientation
            # comes from the caller, which for MLB is the Stats API's own
            # home/away -- the authority -- rather than anything inferred here.
            #
            # Only ever placeholder -> real. A real team is never overwritten,
            # so a genuine schedule correction (a game moved, teams swapped) is
            # still nothing this touches.
            _resolve_placeholder_sides(con, hit["game_id"], home_id,
                                       away_id, iso)
            con.commit()
            return hit["game_id"]

        gid = _match_game(con, league, home_id, away_id, iso)
        if gid is None:
            base = (f"{league.lower()}:{iso[:10]}:"
                    f"{_slug(away_id.split(':')[-1])}@"
                    f"{_slug(home_id.split(':')[-1])}")
            gid = _unique_id(con, "games", "game_id", base)
            con.execute("INSERT INTO games VALUES(?,?,?,?,?,?,?)",
                        (gid, league, iso, home_id, away_id,
                         status or "scheduled", time.time()))
        elif status:
            con.execute("UPDATE games SET status=? WHERE game_id=?",
                        (status, gid))
        con.execute("INSERT OR REPLACE INTO game_alias VALUES(?,?,?,?)",
                    (source, key, gid, time.time()))
        con.commit()
    return gid


def _resolve_placeholder_sides(con, game_id: str, home_id: str,
                               away_id: str, iso: str | None = None) -> bool:
    """Replace a stored bracket slot with the real team now known for it.

    Each side independently: the wild card games are published half-resolved
    ("AL Wild Card #2 at New York Yankees"), so one side is a club from the
    start and only the other needs filling in.

    Returns whether anything changed, which is what lets a caller report it.
    """
    row = con.execute(
        "SELECT home_team_id, away_team_id, commence_time "
        "FROM games WHERE game_id = ?", (game_id,)).fetchone()
    if not row:
        return False

    sets, args = [], []
    for col, stored, incoming in (("home_team_id", row["home_team_id"], home_id),
                                  ("away_team_id", row["away_team_id"], away_id)):
        if (stored != incoming and incoming and is_placeholder_team(stored)
                and not is_placeholder_team(incoming)):
            sets.append(f"{col}=?")
            args.append(incoming)

    # THE PROVISIONAL START TIME, which is the same bug one field over and the
    # reason correcting the teams alone changed nothing. A bracket slot carries
    # a placeholder kickoff too: the 2026-10-03 postseason games were stored at
    # 07:33Z, 08:33Z and 10:33Z -- nobody plays baseball at half past two in the
    # morning -- while the board had them at 17:00Z to 22:30Z. GAME_MATCH_WINDOW_H
    # is 3 hours, so link_game missed by six, and every row stayed unlinked even
    # once both teams were right.
    #
    # GATED ON WHETHER ANYTHING HAS BEEN GRADED, not on whether a side is still
    # a slot. The first version of this required a placeholder side, and that
    # coupling is wrong in a way the repair exposed immediately: the teams get
    # corrected on the first sync that sees them, so a game fixed by an earlier
    # pass would keep its 07:33Z start FOREVER -- the one condition that would
    # have let the time through had just been cleared by the same mechanism.
    #
    # What actually needs protecting is the lookahead guard
    # (`board.updated < commence_time`). Moving a start time under rows already
    # graded against it would turn post-game observations into predictions,
    # which is the one error this archive exists to make impossible. So the
    # schedule -- the authority on when a game starts -- may correct the time
    # freely until the first leg is graded, and never afterwards. That also
    # covers an ordinary rescheduling, which the placeholder test never did.
    if iso and row["commence_time"] != iso and not con.execute(
            "SELECT 1 FROM graded_legs WHERE game_id = ? LIMIT 1",
            (game_id,)).fetchone():
        sets.append("commence_time=?")
        args.append(iso)

    if not sets:
        return False
    con.execute(f"UPDATE games SET {', '.join(sets)} WHERE game_id=?",
                (*args, game_id))
    return True


def _match_game(con, league: str, home_id: str, away_id: str,
                iso: str) -> str | None:
    """The existing game these teams played nearest this time, if any."""
    want = _epoch(iso)
    if want is None:
        return None
    rows = con.execute(
        """SELECT game_id, commence_time FROM games
           WHERE league=? AND home_team_id=? AND away_team_id=?""",
        (league, home_id, away_id)).fetchall()
    best, best_gap = None, None
    for r in rows:
        got = _epoch(r["commence_time"])
        if got is None:
            continue
        gap = abs(got - want)
        if gap <= GAME_MATCH_WINDOW_H * 3600 and (best_gap is None
                                                  or gap < best_gap):
            best, best_gap = r["game_id"], gap
    return best


def link_game(source: str, source_id: str, league: str, commence_time,
              team_a: str, team_b: str,
              a_abbr: str | None = None, b_abbr: str | None = None) -> str | None:
    """Attach a source's game key to an EXISTING game, teams in either order.

    For sources that name both teams without saying which is home. A PrizePicks
    board row carries the player's team and, in `description`, the opponent --
    and nothing about venue, so `TB` against `NYM` is the same string whoever
    is hosting.

    Such a source must not CREATE a game: picking an orientation would be a
    coin flip that becomes a duplicate the moment the real schedule arrives
    with the other one. So this links or returns None, and games are created
    only by run/sync_games.py from the league's own schedule.

    None is the honest answer for a board row posted before the schedule was
    synced, or for a league with no schedule adapter yet. The row still stores;
    it just carries no game_id until a later scrape links it.

    Teams are LOOKED UP, not resolved: a link that creates is how `mlb:chc`
    ends up beside `mlb:chicago_cubs`. An opponent reaches us as a bare
    abbreviation ("MIA" in `description`), so it can only be found once some
    row has taught the crosswalk that pairing -- which any Marlins player's row
    does, carrying player_team and player_team_name together.
    """
    league = (league or "").strip().upper()
    iso = _iso(commence_time)
    a = find_team(league, team_a, a_abbr)
    b = find_team(league, team_b, b_abbr)
    want = _epoch(iso)
    if not league or not a or not b or want is None:
        return None

    con = db.connect()
    key = str(source_id)
    with db.write_lock:
        hit = con.execute(
            "SELECT game_id FROM game_alias WHERE source=? AND source_id=?",
            (source, key)).fetchone()
        if hit:
            return hit["game_id"]

        rows = con.execute(
            """SELECT game_id, commence_time FROM games
               WHERE league=? AND ((home_team_id=? AND away_team_id=?)
                                OR (home_team_id=? AND away_team_id=?))""",
            (league, a, b, b, a)).fetchall()
        best, best_gap = None, None
        for r in rows:
            got = _epoch(r["commence_time"])
            if got is None:
                continue
            gap = abs(got - want)
            if gap <= GAME_MATCH_WINDOW_H * 3600 and (best_gap is None
                                                      or gap < best_gap):
                best, best_gap = r["game_id"], gap
        if best is None:
            return None
        con.execute("INSERT OR REPLACE INTO game_alias VALUES(?,?,?,?)",
                    (source, key, best, time.time()))
        con.commit()
    return best


def game_for_team(league: str, team_id: str, date: str,
                  start=None) -> str | None:
    """The game this team played on this LOCAL date, or None if not exactly one
    (a moved kickoff defers to the row at `start`, a duplicate games row for
    the same kickoff defers to the ESPN-identified one, and a fixture no other
    source or board row corroborates loses to one that is -- see below).

    For sources that identify a player's game only by his team and the day --
    matched book quotes carry `player_team` and nothing else. Returns None on a
    doubleheader rather than picking, since "the Cubs on Tuesday" genuinely
    does not say which game.

    The date is compared in local time because that is how a slate is named;
    games are stored in UTC, where a 19:05 Eastern start is already tomorrow.
    """
    league = (league or "").strip().upper()
    if not league or not team_id or not date:
        return None
    con = db.connect()
    hits = []
    for r in con.execute(
            """SELECT game_id, commence_time, home_team_id, away_team_id
               FROM games WHERE league=? AND (home_team_id=? OR away_team_id=?)""",
            (league, team_id, team_id)):
        ts = _epoch(r["commence_time"])
        if ts is None:
            continue
        local = datetime.datetime.fromtimestamp(
            ts, datetime.timezone.utc).astimezone().date().isoformat()
        if local == date:
            hits.append(r)
    if len(hits) == 1:
        return hits[0]["game_id"]
    # A MOVED KICKOFF LEAVES ITS OLD ROW BEHIND. Oregon-Nebraska was listed at
    # 16:00Z on 10-17, then moved to 03:00Z; ParlayAPI issued a new event id,
    # the 11-hour gap is outside GAME_MATCH_WINDOW_H, so a second games row was
    # made and the first never went away -- 374 Oregon and Nebraska poller rows
    # sat unlinked on 2026-10-15. The caller's own start time says which row
    # it means, and settlement (`_match_game`, nearest kickoff) lands on the
    # same one. Also separates a doubleheader when the row knows its start.
    want = _epoch(start) if start is not None else None
    if len(hits) > 1 and want is not None:
        near = [r for r in hits
                if abs(_epoch(r["commence_time"]) - want) <= START_MATCH_S]
        if len(near) == 1:
            return near[0]["game_id"]
        if near:
            hits = near
    # TWO ROWS, ONE GAME. A duplicate opponent identity -- the odds feed's
    # "Wisconsin" beside the schedule's "Wisconsin Badgers" -- makes a second
    # games row for the same kickoff, and 1,801 of 9,293 CFB poller rows sat
    # unlinked on 2026-10-15 because the team "played twice". Settlement
    # resolves ESPN's event through ESPN's own team aliases, so the row whose
    # BOTH sides carry an espn alias is the one that will hold the result.
    # Exactly one such row, or still None: a doubleheader has two.
    if len(hits) > 1:
        espn = {r["team_id"] for r in con.execute(
            "SELECT team_id FROM team_alias WHERE source='espn' AND league=?",
            (league,))}
        canon = [r["game_id"] for r in hits
                 if r["home_team_id"] in espn and r["away_team_id"] in espn]
        if len(canon) == 1:
            return canon[0]
    # A FIXTURE NOTHING ELSE HAS SEEN. ParlayAPI's basketball_nba /events also
    # lists events that are not games: on 2026-10-15 it carried 11 within a
    # day, on a four-minute grid (19:03Z, 19:07Z, 19:11Z ...) that slides hours
    # later between calls, absent from /scores, and none ever got a box score,
    # an ESPN event or a prop -- 119 such NBA rows since 10-01. The Knicks had
    # five of them beside the real Raptors game, so a start-less lookup ("the
    # Knicks today") returned None and that night's closing lines were never
    # snapshotted. A real game is CORROBORATED: some other source names it
    # (espn, prizepicks, mlb_statsapi) or a board row links to it, and board
    # rows only come from real prop listings. Exactly one corroborated row
    # wins; two (a real doubleheader) still return None.
    if len(hits) > 1:
        # `board` belongs to boardstore, which imports this module.
        board = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='board'").fetchone()
        sql = ("SELECT 1 FROM game_alias WHERE game_id=:g AND source!='parlayapi'"
               + (" UNION ALL SELECT 1 FROM board WHERE game_id=:g" if board
                  else "") + " LIMIT 1")
        seen = [r["game_id"] for r in hits
                if con.execute(sql, {"g": r["game_id"]}).fetchone()]
        if len(seen) == 1:
            return seen[0]
    return None


def game_id_for(source: str, source_id: str) -> str | None:
    """Pure lookup: the id this source's key maps to, or None. Never creates."""
    r = db.connect().execute(
        "SELECT game_id FROM game_alias WHERE source=? AND source_id=?",
        (source, str(source_id))).fetchone()
    return r["game_id"] if r else None


# ---------- players ----------

def resolve_player(source: str, name: str, league: str,
                   source_id: str | None = None,
                   team: str | None = None,
                   team_abbr: str | None = None) -> str | None:
    """Internal player_id. Creates on first sight; None when ambiguous.

    None means "two known players share this name and the team did not
    separate them" -- the caller should drop the row rather than file it under
    a guess. The case lands in `identity_conflicts` with both candidates.
    """
    league = (league or "").strip().upper()
    nk = name_key(name)
    if not nk or not league:
        return None
    team_id = (resolve_team(source, league, team, team_abbr)
               if (team or team_abbr) else None)
    key = (str(source_id) if source_id is not None
           else name_alias_key(name, team_id))

    con = db.connect()
    with db.write_lock:
        hit = con.execute(
            """SELECT player_id FROM player_alias
               WHERE source=? AND league=? AND source_key=?""",
            (source, league, key)).fetchone()
        if hit:
            if team_id:  # keep last-seen team current without touching identity
                con.execute("UPDATE players SET team_id=? WHERE player_id=?",
                            (team_id, hit["player_id"]))
                con.commit()
            return hit["player_id"]

        cands = con.execute(
            "SELECT player_id, team_id FROM players WHERE league=? AND name_key=?",
            (league, nk)).fetchall()

        # A source with real ids is authoritative about its own ids: two
        # DIFFERENT ids from ONE source are two different people, however alike
        # the names. Without this the second Will Smith folds into the first.
        if source_id is not None and cands:
            claimed = {r["player_id"] for r in con.execute(
                """SELECT player_id FROM player_alias
                   WHERE source=? AND league=? AND source_key<>?""",
                (source, league, key))}
            cands = [c for c in cands if c["player_id"] not in claimed]

        if len(cands) > 1:
            narrowed = [c for c in cands if team_id and c["team_id"] == team_id]
            if len(narrowed) != 1:
                _record_conflict(con, "player", source, key, name, league,
                                 team or team_abbr or "",
                                 [c["player_id"] for c in cands])
                con.commit()
                return None
            cands = narrowed

        if cands:
            pid = cands[0]["player_id"]
            if team_id:
                con.execute("UPDATE players SET team_id=? WHERE player_id=?",
                            (team_id, pid))
        else:
            pid = _unique_id(con, "players", "player_id",
                             f"{league.lower()}:{_slug(nk)}")
            con.execute("INSERT INTO players VALUES(?,?,?,?,?,?)",
                        (pid, name, nk, league, team_id, time.time()))

        con.execute("INSERT OR REPLACE INTO player_alias VALUES(?,?,?,?,?,?)",
                    (source, league, key, pid, name, time.time()))
        con.commit()
    return pid


def name_alias_key(name: str, team_id: str | None = None) -> str:
    """The alias key for a source that has no player ids of its own.

    The team is IN the key, not merely consulted, because `name_key` alone is
    the very thing that collides. Keyed on the name only, the first Will Smith
    to arrive would answer for the second one forever: the fast path would hit
    before the team was ever compared, and the disambiguation below would never
    run. This is that bug's fix, and it is why the key is not just the name.

    A trade therefore produces a new key, which re-resolves to the same player
    whenever the name is unique -- and correctly refuses when it is not, since
    "a Will Smith moved to Seattle" does not say which one.
    """
    nk = name_key(name)
    return f"{nk}@{team_id}" if team_id else nk


def player_id_for(source: str, source_key: str,
                  league: str) -> str | None:
    """Pure lookup. Never creates, never fuzzy-matches. For read paths."""
    r = db.connect().execute(
        """SELECT player_id FROM player_alias
           WHERE source=? AND league=? AND source_key=?""",
        (source, (league or "").strip().upper(), str(source_key))).fetchone()
    return r["player_id"] if r else None


def split_player(player_id: str, source: str, source_key: str, league: str,
                 name: str, team: str | None = None) -> str:
    """Move one source's alias off a shared id onto a NEW player.

    The repair for a collision that was merged before anyone noticed there were
    two people. Facts already written under the old id are NOT rewritten --
    this stops the bleeding, it does not clean up behind it -- so anything
    filed before the split stays mixed and should be re-derived from the
    event log if it matters.
    """
    league = (league or "").strip().upper()
    # Resolved BEFORE the lock is taken: db.write_lock is a plain Lock, not an
    # RLock, so calling another resolver inside the critical section deadlocks
    # the process rather than failing.
    tid = resolve_team(source, league, team) if team else None
    con = db.connect()
    with db.write_lock:
        old = con.execute("SELECT * FROM players WHERE player_id=?",
                          (player_id,)).fetchone()
        if old is None:
            raise KeyError(f"no such player_id: {player_id}")
        new_id = _unique_id(con, "players", "player_id",
                            f"{old['league'].lower()}:{_slug(name_key(name))}")
        con.execute("INSERT INTO players VALUES(?,?,?,?,?,?)",
                    (new_id, name, name_key(name), old["league"],
                     old["team_id"], time.time()))
        con.execute(
            """UPDATE player_alias SET player_id=?, name=?
               WHERE source=? AND league=? AND source_key=?""",
            (new_id, name, source, league, str(source_key)))
        if tid:
            con.execute("UPDATE players SET team_id=? WHERE player_id=?",
                        (tid, new_id))
        con.execute(
            """DELETE FROM identity_conflicts
               WHERE kind='player' AND source=? AND source_key=?""",
            (source, str(source_key)))
        con.commit()
    return new_id


# ---------- inspection ----------

def prune_conflicts() -> list[str]:
    """Drop conflicts that the crosswalk has since learned how to resolve.

    A conflict is a snapshot of what was unknowable AT THE MOMENT it was
    recorded, and nothing ever re-checked it. So a team that another source
    taught us minutes later stayed on the list forever, and the watchdog raised
    it every night at 18:30.

    Measured 2026-09-08: both outstanding conflicts were "Tigers (CFB)", and
    one of them -- source_key `mizz` -- had been resolvable to cfb:mizz since
    nine minutes after it was recorded, because parlayapi supplied the
    abbreviation the PrizePicks row lacked. Only `mem` (Memphis) is genuinely
    still unknown.

    That matters more than the tidiness: an alert that fires on an already
    solved problem is how the alert stops being read, and this one shares its
    push with two real findings.

    Returns the source_keys cleared, so a caller can say what it healed.
    """
    con = db.connect()
    rows = con.execute("SELECT kind, source, source_key, name, league "
                       "FROM identity_conflicts").fetchall()
    cleared = []
    for r in rows:
        if r["kind"] == "player":
            # A PLAYER CONFLICT CLEARS WHEN AN EXPLICIT ALIAS EXISTS for that
            # exact (source, source_key, league). This used to `continue`,
            # reasoning that re-checking a player would be "guessing at exactly
            # the thing the conflict exists to refuse to guess at".
            #
            # That conflated two different things. Re-running the FUZZY
            # resolver would indeed be guessing -- it is what failed in the
            # first place. Reading player_alias is not: a row there is a
            # decision somebody already made, by hand or from an authoritative
            # source. Checking whether the decision exists is reading a fact.
            #
            # Without this, a player conflict was permanent. The five
            # outstanding on 2026-09-19 (two Max Muncys, two José Fermíns) had
            # been bound correctly and would still have been pushed every night
            # forever -- which is exactly the "alert that fires on an already
            # solved problem" this function was written to stop.
            if player_id_for(r["source"], r["source_key"], r["league"]):
                cleared.append((r["kind"], r["source"], r["source_key"]))
            continue

        if find_team(r["league"], name=r["name"], abbr=r["source_key"]):
            cleared.append((r["kind"], r["source"], r["source_key"]))
    if cleared:
        with db.write_lock:
            con.executemany(
                "DELETE FROM identity_conflicts "
                "WHERE kind=? AND source=? AND source_key=?", cleared)
            con.commit()
    # Callers (run.watchdog, the digest) report these as source_keys.
    return [k for _kind, _src, k in cleared]


def conflicts(kind: str | None = None, limit: int = 100,
              prune: bool = True) -> list:
    """Outstanding ambiguities. Prunes the ones that no longer are.

    Pruning on read, and on by default, because every caller wants the CURRENT
    list -- the watchdog, the doctor and the UI were all reporting conflicts
    that had resolved themselves. Pass prune=False for a raw look at the table.
    """
    if prune:
        prune_conflicts()
    q = ("SELECT * FROM identity_conflicts "
         + ("WHERE kind=? " if kind else "")
         + "ORDER BY seen DESC, last_ts DESC LIMIT ?")
    args = (kind, limit) if kind else (limit,)
    return db.connect().execute(q, args).fetchall()


def stats() -> dict:
    con = db.connect()

    def one(q):
        return con.execute(q).fetchone()[0]

    return {
        "teams": one("SELECT COUNT(*) FROM teams"),
        "games": one("SELECT COUNT(*) FROM games"),
        "game_aliases": one("SELECT COUNT(*) FROM game_alias"),
        "players": one("SELECT COUNT(*) FROM players"),
        "player_aliases": one("SELECT COUNT(*) FROM player_alias"),
        "conflicts": one("SELECT COUNT(*) FROM identity_conflicts"),
        "sources": [r[0] for r in con.execute(
            "SELECT DISTINCT source FROM player_alias ORDER BY source")],
    }
