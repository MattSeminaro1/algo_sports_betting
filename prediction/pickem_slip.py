"""Parse the slip that dom.js read off the page.

dom.js ships the slip's visible TEXT rather than a DOM parse, because class
names are generated and change per release while the words on screen do not.
This turns that text into legs.

The text arrives roughly as the panel reads, e.g.

    Jade Melbourne
    WNBA - SEA
    More
    20 Pts+Rebs+Asts
    Zack Gelof
    MLB - ATH
    Less
    0.5 Runs
    3 Picks
    6x
    $20.00

so a leg is a side token ("More"/"Less") with a "<line> <stat>" line near it and
a player name above. Parsing is deliberately tolerant: unrecognised lines are
skipped rather than aborting, and whatever cannot be read is reported as missing
instead of guessed.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SLIP_LATEST = ROOT / "data" / "pickem_slips" / "slip_latest.json"

SIDE_MAP = {"more": "over", "over": "over", "less": "under", "under": "under"}
# The line and stat render with NO separator: "5.5Hitter FS", "0.5Runs".
# Tolerate an optional space so both layouts parse.
LINE_STAT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([A-Za-z][^\n]{1,39})$")
MULT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*x$", re.I)
MONEY_RE = re.compile(r"^\$\s*(\d+(?:\.\d+)?)$")
# "2 Players Selected" is what the panel actually says; "N Picks" kept as a
# fallback in case the wording differs by entry type.
PICKS_RE = re.compile(r"^(\d+)\s+(?:players?\s+selected|picks?)$", re.I)
# team/position subtitle: "MLBATH - OF", "WNBA - SEA", "MLBMIN - IF"
TEAM_RE = re.compile(r"^[A-Z0-9]{2,12}\s*[-–]\s*[A-Za-z0-9]{1,5}$")
# Matchup row. Three layouts, depending on the game's state:
#   "vs MIN 20m 2s"                  -- imminent: opponent then a countdown
#   "Wed, Aug 26 9:00 PM @ SEA"      -- later today: date/time THEN opponent
#   "PHX 31 vsWAS 39"                -- LIVE: running score, and no space
#                                       between "vs" and the opponent
# The space after vs/@ is therefore optional; requiring it let the live score
# row through to be read as a player's name.
MATCHUP_RE = re.compile(r"(?:^|\s)(?:vs\.?|@)\s*[A-Za-z]{2,5}\b", re.I)

# Live-only rows, none of which existed in the pre-game layout:
#   "Cur. 9"    the player's CURRENT value for this stat
#   "Q2 1:09"   the game clock
CURRENT_RE = re.compile(r"^cur\.?\s*[-+]?\d+(?:\.\d+)?$", re.I)
CLOCK_RE = re.compile(
    r"^(?:q[1-4]|h[12]|ot\d*|top|bot|bottom|end|half(?:time)?|final|"
    r"delay(?:ed)?|susp|postponed|warmup|pregame|intermission|"
    r"\d{1,2}(?:st|nd|rd|th))\b.*$", re.I)
# chrome the panel prints around the legs
CHROME = {"current lineup", "clear", "power play", "flex play", "place entry",
          "minimum guarantee", "1st place pays", "2 correct pays",
          "remove", "edit"}


# ---------------------------------------------------------------- stat names
#
# The slip panel ABBREVIATES: "1.5TB", "5.5Hitter FS", "2.5Ks", where the board
# and the matched book data say "Total Bases", "Hitter Fantasy Score", "Pitcher
# Strikeouts". Every lookup keyed on the slip's spelling therefore missed, and
# the leg reported as unpriced while books priced it fine.
#
# Resolution uses the board rather than a hardcoded table, because the board is
# the same source PrizePicks renders from and it cannot drift out of sync. The
# board narrows by (player, line) -- unique 65% of the time on its own -- and
# the abbreviation settles the rest.
#
# Only genuine idioms that no string rule can derive live here.
_STAT_ALIASES = {
    "ks": "strikeouts",
    "fs": "fantasy score",
    "tb": "total bases",
    "pts": "points", "rebs": "rebounds", "asts": "assists",
    "hr": "home runs", "rbi": "rbis", "sb": "stolen bases",
    "bb": "walks", "so": "strikeouts",
}

BOARD_JSONL = ROOT / "data" / "board_latest.jsonl"
# Written by the bridge from the /projections calls the page itself makes, so
# it reflects the board as it is RIGHT NOW rather than at the 17:00 scrape.
# PrizePicks adds and moves lines all evening; a leg added after the scrape
# resolved against nothing at all.
LIVE_JSONL = ROOT / "data" / "pickem_live" / "board_live.jsonl"

_board_cache: tuple[tuple, dict] | None = None


def _sig() -> tuple:
    out = []
    for p in (LIVE_JSONL, BOARD_JSONL):
        try:
            st = p.stat()
            out.append((p.name, st.st_mtime, st.st_size))
        except OSError:
            out.append((p.name, 0, 0))
    return tuple(out)


def _use_store() -> bool:
    """Is the SQLite board populated? Falls back to the JSONL files if not.

    The store is the fast path -- an indexed lookup instead of parsing 21MB of
    JSONL -- but a fresh clone or a machine that has not run the importer yet
    should still work, so absence is a fallback rather than an error.
    """
    try:
        from shared.boardstore import stats
        return stats()["rows"] > 0
    except Exception:  # noqa: BLE001
        return False


def _board_by_player() -> dict:
    """name_key -> {stat_type, ...}, ignoring the line.

    Live lines move -- Alyssa Thomas went 27.5 -> 28.5 mid-game -- so keying
    resolution on (player, line) misses exactly when the slip is live. The
    stat name does not move, so the player alone is the stable key; the
    abbreviation still has to pick among that player's stats.
    """
    idx: dict = {}
    for (nk, _line), stats in _board().items():
        idx.setdefault(nk, set()).update(stats)
    return idx


def _board() -> dict:
    """(name_key, line) -> {stat_type, ...}, live board first.

    Both sources are merged rather than one chosen: the live board carries
    whatever the page has loaded (often a single league), while the snapshot
    covers everything scraped at 17:00. A union resolves more legs than either
    alone, and a stat name is a stat name whichever board it came from.

    Cached on both files' (mtime, size) so the live board is picked up within a
    second of the bridge writing it, without re-parsing on every lookup.
    """
    global _board_cache
    sig = _sig()
    if _board_cache and _board_cache[0] == sig:
        return _board_cache[1]

    from shared.names import name_key
    idx: dict = {}
    for path in (BOARD_JSONL, LIVE_JSONL):     # live second so it wins ties
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for l in text.splitlines():
            if not l.strip():
                continue
            try:
                b = json.loads(l)
            except json.JSONDecodeError:
                continue
            nm, st, ln = (b.get("player_display_name"), b.get("stat_type"),
                          b.get("line_score"))
            if nm and st and ln is not None:
                idx.setdefault((name_key(nm), float(ln)), set()).add(st)
    _board_cache = (sig, idx)
    return idx


def board_row_for(player: str, stat: str,
                  line: float | None = None) -> dict | None:
    """The board row behind a leg, live board first.

    The exact line is preferred but not required: live lines move, and a row
    for the same player and stat still carries the right league and game time,
    which is all the callers want from it.
    """
    if _use_store():
        from shared.boardstore import row_for
        r = row_for(player, stat, line)
        if r is None:
            return None
        # Shaped like a board row so callers need not know the source.
        return {"projection_id": r["projection_id"],
                "player_display_name": r["player"], "player_team": r["team"],
                "league": r["league"], "stat_type": r["stat"],
                "line_score": r["line"], "tier": r["tier"],
                "status": r["status"], "start_time": r["start_time"],
                "is_promo": bool(r["is_promo"])}

    from shared.names import name_key
    nk = name_key(player)
    st = (stat or "").lower()
    near = None          # (distance, row) -- the closest line seen so far
    for path in (LIVE_JSONL, BOARD_JSONL):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for l in text.splitlines():
            if not l.strip():
                continue
            try:
                b = json.loads(l)
            except json.JSONDecodeError:
                continue
            if name_key(b.get("player_display_name") or "") != nk:
                continue
            if (b.get("stat_type") or "").lower() != st:
                continue
            if line is None or b.get("line_score") is None:
                return b
            d = abs(float(b["line_score"]) - line)
            if d < 1e-9:
                return b
            # NEAREST line, not the first seen. The fallback fires whenever a
            # live line has drifted off the board, which is most of the time in
            # play -- and taking the first row handed a drifted full-game leg
            # (Clark PRA 37.5) back a WNBA1H row at 22.5, mislabelling it a
            # period prop. The closest line is almost always the right league.
            if near is None or d < near[0]:
                near = (d, b)
    return near[1] if near else None


def league_for(player: str, stat: str, line: float | None = None) -> str | None:
    """League for a leg, from whichever board knows it.

    Delegates to board_row_for so the exact-line preference is applied here
    too. Scanning independently returned the first (player, stat) row, which
    for a player listed under both WNBA and WNBA1H was a coin toss -- and got a
    full-game leg tagged as a first-half prop.
    """
    row = board_row_for(player, stat, line)
    return (row or {}).get("league")


def _expand(abbrev: str) -> str:
    """Expand abbreviated words: 'Hitter FS' -> 'hitter fantasy score'."""
    out = []
    for w in abbrev.lower().replace("+", " + ").split():
        out.append(_STAT_ALIASES.get(w.strip("."), w))
    return " ".join(out).replace(" + ", "+")


def _matches(abbrev: str, full: str) -> bool:
    a, f = _expand(abbrev), full.lower().strip()
    raw = abbrev.lower().strip()
    if a == f or f == raw:
        return True
    if f.startswith(a) or f.endswith(a):
        return True
    # Initials: "PRA" is Pts+Rebs+Asts, "PR" is Pts+Rebs. The live slip uses
    # these constantly and no prefix rule reaches them.
    words = [w for w in f.replace("+", " ").split() if w]
    if len(words) > 1:
        initials = "".join(w[0] for w in words)
        if raw.replace(" ", "").replace("+", "") == initials:
            return True
    # every expanded token must appear, in order
    ft = f.replace("+", " + ").split()
    at = a.replace("+", " + ").split()
    i = 0
    for tok in ft:
        if i < len(at) and (tok == at[i] or tok.startswith(at[i])):
            i += 1
    return i == len(at)


def resolve_stat(player: str, abbrev: str, line: float) -> tuple[str, str | None]:
    """Map the slip's abbreviated stat to the board's full name.

    Returns (resolved_or_original, warning). Never guesses between equally good
    candidates -- an ambiguous leg keeps its abbreviation and says so, because a
    wrong stat silently prices a different market.
    """
    from shared.names import name_key
    nk = name_key(player)
    if _use_store():
        from shared.boardstore import stats_for
        cands = stats_for(player, line) or stats_for(player)
    else:
        cands = _board().get((nk, float(line)))
        if not cands:
            # The line has moved (live) or the leg was added after the scrape.
            # Fall back to every stat this player is on: the abbreviation still
            # has to identify one, widening the search without loosening it.
            cands = _board_by_player().get(nk)
    if not cands:
        return abbrev, None                      # nothing to resolve against
    if abbrev in cands:
        return abbrev, None                      # already the full name
    hits = [c for c in cands if _matches(abbrev, c)]
    if len(hits) == 1:
        return hits[0], None
    if not hits:
        return abbrev, (f"stat {abbrev!r} matched none of the board's "
                        f"{sorted(cands)} for {player} at {line:g}")
    return abbrev, (f"stat {abbrev!r} is ambiguous between {sorted(hits)} "
                    f"for {player} at {line:g}")


@dataclass
class SlipLeg:
    side: str | None          # None when the selection marker was not found
    player: str
    stat: str
    line: float

    def as_arg(self) -> str:
        return f"{self.side} {self.player} / {self.stat} / {self.line:g}"


@dataclass
class Slip:
    legs: list[SlipLeg] = field(default_factory=list)
    multiplier: float | None = None
    stake: float | None = None
    n_picks: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return bool(self.legs) and all(
            l.player and l.stat and l.line is not None and l.side
            for l in self.legs)


# Attribute values that positively mark a chosen button, in priority order.
# aria state is checked first because it is semantic and stable; class-name
# matching is a fallback because those names are generated.
_ARIA_TRUE = ("aria-pressed", "aria-checked", "aria-selected")
_SELECTED_WORDS = ("selected", "active", "chosen", "picked", "is-on", "checked")


def _looks_selected(s: dict) -> bool | None:
    """True/False if a marker is found, None if this element carries no signal."""
    attrs = {**(s.get("parent_attrs") or {}), **(s.get("attrs") or {})}
    for k in _ARIA_TRUE:
        if k in attrs:
            return str(attrs[k]).lower() == "true"
    blob = " ".join(f"{k}={v}" for k, v in attrs.items()
                    if k in ("class", "data-selected", "data-state",
                             "data-active", "data-checked")).lower()
    if blob:
        if any(w in blob for w in _SELECTED_WORDS):
            return True
        return False if "class" in attrs else None
    return None


def _selected_sides(sides: list[dict]) -> list[str | None]:
    """Which side is chosen for each leg, from the captured markers.

    Side tokens arrive in document order, two per leg (More then Less), so they
    pair up. Within a pair, prefer an explicit marker; if neither is marked but
    they differ in styling, the one that differs from the pair's default is the
    chosen one -- a highlighted button is exactly what a selection looks like.
    Returns None for a pair that gives no usable signal, rather than a guess.
    """
    out: list[str | None] = []
    for a, b in zip(sides[0::2], sides[1::2]):
        sa, sb = _looks_selected(a), _looks_selected(b)
        if sa is True and sb is not True:
            out.append(SIDE_MAP.get(a.get("text", "").lower()))
            continue
        if sb is True and sa is not True:
            out.append(SIDE_MAP.get(b.get("text", "").lower()))
            continue
        # no explicit marker: fall back to a visual difference
        ka = (a.get("style") or {})
        kb = (b.get("style") or {})
        keys = ("backgroundColor", "color", "borderColor", "fontWeight")
        diff = [k for k in keys if ka.get(k) != kb.get(k)]
        if not diff:
            out.append(None)
            continue
        # the selected control is the one whose background is not transparent
        for tok, other in ((a, b), (b, a)):
            bg = (tok.get("style") or {}).get("backgroundColor", "")
            obg = (other.get("style") or {}).get("backgroundColor", "")
            if bg and bg != obg and "rgba(0, 0, 0, 0)" not in bg:
                out.append(SIDE_MAP.get(tok.get("text", "").lower()))
                break
        else:
            out.append(None)
    return out


def _is_chrome(s: str) -> bool:
    low = s.lower().strip()
    return low in CHROME or low.startswith("you must hit") \
        or low.startswith("in the event of")


def parse_text(text: str, sides: list[dict] | None = None) -> Slip:
    """Turn the slip panel's innerText into legs.

    The panel renders a leg as:

        Lawrence Butler          <- player
        MLBATH - OF              <- team/position
        vs MIN 20m 2s            <- matchup + countdown
        5.5Hitter FS             <- line and stat, NO separator
        More                     <- both sides always render
        Less

    so the "<line><stat>" row anchors a leg, not the side token -- the side
    tokens come in pairs and say nothing about which was chosen. `sides` (from
    dom.js) carries the selection markers; without it the side is left None
    rather than guessed, because guessing inverts the leg and its EV.
    """
    lines = [l.strip() for l in (text or "").split("\n")]
    lines = [l for l in lines if l]
    slip = Slip()

    picked = _selected_sides(sides) if sides else []

    # each "<line><stat>" row is one leg
    anchors = [i for i, l in enumerate(lines)
               if LINE_STAT_RE.match(l) and not PICKS_RE.match(l)
               and not MULT_RE.match(l) and not _is_chrome(l)
               and not MATCHUP_RE.search(l)]

    for n, i in enumerate(anchors):
        m = LINE_STAT_RE.match(lines[i])
        line_val, stat = float(m.group(1)), m.group(2).strip()

        # Player name: nearest preceding line that is not a subtitle, matchup,
        # side token, money figure, multiplier or panel chrome.
        #
        # Pattern rules alone are not enough. The live panel emits a changing
        # set of status rows -- "Q2 1:09", "Halftime", "End of 3rd", "Delayed"
        # -- and blacklisting them one at a time loses a race against whatever
        # the next game state prints. "Halftime" was read as a player's name
        # and took two legs down with it.
        #
        # So candidates are checked against the BOARD, which is the authority
        # on who exists. A pattern-clean line that no board knows is not a
        # player. The blacklist stays as a first filter because it is cheap and
        # catches most rows before the lookup.
        known = _board_by_player()
        cands = []
        for j in range(i - 1, max(i - 8, -1), -1):
            cand = lines[j]
            if (cand.lower() in SIDE_MAP or TEAM_RE.match(cand)
                    or MATCHUP_RE.search(cand) or MONEY_RE.match(cand)
                    or CURRENT_RE.match(cand) or CLOCK_RE.match(cand)
                    or MULT_RE.match(cand) or LINE_STAT_RE.match(cand)
                    or PICKS_RE.match(cand) or _is_chrome(cand)):
                continue
            if len(cand) < 2 or len(cand) > 40:
                continue
            cands.append(cand)

        from shared.names import name_key
        player = next((c for c in cands if name_key(c) in known), None)
        if player is None:
            player = cands[0] if cands else None
            if player is not None and known:
                slip.warnings.append(
                    f"{player!r} is not on any board -- it may be a status row "
                    f"read as a name; the leg's prices will not resolve")
        if not player:
            slip.warnings.append(f"no player name found above '{lines[i]}'")
            continue

        stat, warn = resolve_stat(player, stat, line_val)
        if warn:
            slip.warnings.append(warn)

        side = picked[n] if n < len(picked) else None
        if side is None:
            slip.warnings.append(
                f"side not determined for {player} {stat} {line_val:g} "
                f"-- both More and Less render, and no selection marker was "
                f"found in the captured attributes")
        slip.legs.append(SlipLeg(side=side, player=player, stat=stat,
                                 line=line_val))

    for l in lines:
        m = MULT_RE.match(l)
        if m and slip.multiplier is None:
            slip.multiplier = float(m.group(1))
        m = MONEY_RE.match(l)
        if m and slip.stake is None:
            slip.stake = float(m.group(1))
        m = PICKS_RE.match(l)
        if m and slip.n_picks is None:
            slip.n_picks = int(m.group(1))

    if slip.n_picks is not None and slip.n_picks != len(slip.legs):
        slip.warnings.append(
            f"page says {slip.n_picks} picks but {len(slip.legs)} were parsed")
    return slip


def load_latest() -> tuple[Slip, dict] | None:
    """Parse the most recent slip the bridge captured."""
    if not SLIP_LATEST.exists():
        return None
    frame = json.loads(SLIP_LATEST.read_text(encoding="utf-8"))
    slip = parse_text(frame.get("text") or "", frame.get("sides"))
    if slip.multiplier is None and frame.get("multiplier"):
        slip.multiplier = float(frame["multiplier"])
    return slip, frame


def _main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    got = load_latest()
    if not got:
        print(f"no slip captured yet ({SLIP_LATEST} missing).")
        print("Load the extension, open PrizePicks and build a slip with the")
        print("bridge running.")
        return
    slip, frame = got
    import datetime
    ts = frame.get("ts")
    when = (datetime.datetime.fromtimestamp(ts / 1000).strftime("%H:%M:%S")
            if ts else "?")
    print(f"slip read at {when} from {str(frame.get('url'))[:60]}")
    print(f"  {len(slip.legs)} legs, displayed multiplier "
          f"{slip.multiplier if slip.multiplier else '?'}x, "
          f"stake {('$%.2f' % slip.stake) if slip.stake else '?'}\n")
    for l in slip.legs:
        print(f"  {str(l.side or '?'):<6} {l.player[:24]:<24} "
              f"{l.stat[:22]:<22} {l.line:g}")
    for w in slip.warnings:
        print(f"  ! {w}")
    if slip.complete:
        print("\nprice it with:")
        args = " ".join(f'"{l.as_arg()}"' for l in slip.legs)
        mult = f" --mult {slip.multiplier:g}" if slip.multiplier else ""
        print(f"  python -m batch_pickem.price_slip {args}{mult}")
    elif slip.legs:
        print("\nsides could not be read; pass them explicitly, e.g.")
        for l in slip.legs:
            print(f'  "over|under {l.player} / {l.stat} / {l.line:g}"')


if __name__ == "__main__":
    _main()
