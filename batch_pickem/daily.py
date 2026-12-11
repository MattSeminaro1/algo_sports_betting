"""Daily job: scrape -> match -> three-section report.

  1. EDGE + CORRELATION RUNDOWN -- the corr_bets categories (same-game pairs,
     team stacks, cross-game mispricing) with EV and breakeven multipliers.
  2. FAIR-LINE CORRELATION PICKS -- for props with no sharp reference, assume
     PrizePicks priced each leg at 50% and rank same-team pairs purely by
     measured correlation lift (joint = 0.25 x lift). MLB only (needs logs).
     Priced off payouts.POWER_MULT, like the other two sections: TOP PLAYS
     ranks all three against each other, so a section with a payout table of
     its own makes that ordering meaningless.
  3. PROMO / GOBLIN LINEUPS -- if flash-sale lines exist, build the highest-EV
     lineups around them. Goblin legs use payout-ratio-implied probabilities
     (2-pick w/ goblin pays 2x, 3-pick w/ one goblin pays 3.5x).

Usage:
  python -m batch_pickem.daily              # full run (opens Chrome for scrape)
  python -m batch_pickem.daily --free       # scrape + Sections 2-3 only: costs ZERO
                                       # Odds API quota (Section 1 reuses the
                                       # last match, marked by its file age)
  python -m batch_pickem.daily --no-scrape  # reuse existing board/matched data
  python -m batch_pickem.daily --min-quota N  # custom quota floor for matching
"""

from __future__ import annotations

import datetime
import io
import json
import subprocess
import sys
import time
from contextlib import redirect_stdout
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

from batch_pickem import corr_bets
from batch_pickem.corr_bets import (Leg, load_legs, pair_joint,
                                    pooled_same_team_lift, _hit)  # noqa: F401
from batch_pickem.lineups import fetch_lineups
from batch_pickem.mlb_stats import MLBStats, STAT_EXTRACTORS
from batch_pickem.pushes import exact_side_prob
from shared.names import name_key
from batch_pickem.payouts import (IMPLIED_GOBLIN_PROB_2PICK, IMPLIED_GOBLIN_PROB_3PICK,
                             entry_multiplier)
from shared import boardedge
from shared.config import get_board_source

ROOT = Path(__file__).resolve().parent.parent
BOARD = ROOT / "data" / "board_latest.jsonl"
MATCHED = ROOT / "data" / "matched_latest.jsonl"
REPORTS = ROOT / "data" / "reports"


def _matched_fresh() -> bool:
    """True only when matched_latest.jsonl was produced TODAY.

    A devigged book probability is valid only for the game it was priced for.
    Reusing yesterday's file -- which is exactly what --free does once the day
    rolls over, and what every run does after the Odds API quota dies -- feeds
    Section 1 players whose games are already over. Section 1 refuses stale
    data outright rather than presenting yesterday's slate as tonight's.
    """
    if not MATCHED.exists():
        return False
    return (datetime.date.fromtimestamp(MATCHED.stat().st_mtime)
            == datetime.date.today())


# A board older than this cannot describe tonight's slate. Nine hours covers
# the intended shape (morning scrape, 5PM report) with room to spare; beyond
# it the afternoon games on the board have already started.
MAX_BOARD_AGE_H = 12.0


def _board_age_hours() -> float | None:
    """Hours since board_latest.jsonl was written; None if there is no board."""
    if not BOARD.exists():
        return None
    return (time.time() - BOARD.stat().st_mtime) / 3600.0


def _board_fresh() -> bool:
    """True only when the board is from TODAY and less than MAX_BOARD_AGE_H old.

    The scrape is allowed to fail without killing the run -- main() prints
    "scrape failed; continuing with existing board" and carries on -- so the
    board on disk may be a day old while everything downstream treats it as
    tonight's slate. Nothing checked that until 2026-09-03, when a 403 on
    /leagues left a 24h-old board in place and the run:

      * derived every lock time from it (_start_map), so all 25 built entries
        were killed as "already locked (earliest leg started)" -- true, but of
        YESTERDAY's games, which reads as "no edge tonight" rather than "the
        scrape failed";
      * matched today's live book prices onto yesterday's PrizePicks lines and
        printed 20+ plays in Sections 1 and 2 as if they were actionable.

    The second is the dangerous one: an empty report is obvious, a confident
    wrong one is not. _matched_fresh() did not catch it because it guards the
    wrong file -- matched_latest.jsonl WAS rewritten that day; it just paired
    fresh quotes with a stale board.

    Both checks matter. Same-day alone would pass a board scraped at 00:30 and
    reused at 5PM; an age cap alone would pass a 23:30 scrape read at 07:00.
    """
    age = _board_age_hours()
    if age is None:
        return False
    return (age <= MAX_BOARD_AGE_H
            and datetime.date.fromtimestamp(BOARD.stat().st_mtime)
            == datetime.date.today())


def _board_age_str() -> str:
    age = _board_age_hours()
    return "MISSING" if age is None else f"{age:.1f}h old"


def _board_stale_banner() -> str:
    """Loud header line when the board cannot be trusted ("" when it can)."""
    if _board_fresh():
        return ""
    return (f"\n** BOARD IS STALE ({_board_age_str()}) -- the scrape did not "
            f"refresh it. **\n"
            f"   Every line below is from a previous slate. Sections 1 and 2 "
            f"are suppressed;\n"
            f"   nothing in this report is placeable. Re-run "
            f"`python -m batch_pickem.scrape` and retry.")


FLASH_DEFAULT_PROB = 0.75  # for non-MLB flash legs we cannot model
_QUOTA_NOTE = {"text": "Feed: not refreshed (--no-scrape run; reusing last match)"}


@dataclass
class Play:
    """One actionable entry, structured so the phone summary and the report
    TOP PLAYS block are readable and self-contained (the old summary grepped
    EV header lines and dropped the legs -- unusable on a phone)."""
    ev: float
    section: str          # "promo" | "edge" | "corr-<league>"
    n_legs: int
    breakeven: float      # multiplier the app must display to be +EV
    legs: list[str]       # short human strings, e.g. "Oyarzabal Shots o2.5 (SPAIN)"
    players: list[str]    # for concentration detection
    confidence: str = "MED"   # HIGH | MED | LOW -- trust in the probabilities
    flash_player: str = ""    # non-empty if this entry uses a flash/discount leg
                              # (single-use: only one such entry is placeable)
    locks_in_min: float | None = None  # minutes until the earliest leg's game
                                       # starts (None = unknown)
    note: str = ""


_PLAYS: list[Play] = []

# Why the TOP PLAYS block ended up the way it did. _DROPS is filled by
# _apply_locks ({"built": n, "reasons": {reason: count}}); _FLASH_REJECTS by
# _usable_flashes (one line per flash row that cannot be tapped in). Both feed
# _no_plays_diagnosis so an empty report explains itself.
_DROPS: dict = {}
_FLASH_REJECTS: list[str] = []

# Risk weight applied to EV for ranking: a shaky +56% should not automatically
# outrank a solid +33%. Weights are deliberately gentle so a much larger EV can
# still win.
_CONF_WEIGHT = {"HIGH": 1.0, "MED": 0.72, "LOW": 0.45}


# Books quoting the same prop more than this far apart are not a consensus.
# Chosen from the 2026-08-26 board (1885 props with 2+ books): p50 dispersion
# 1.50c, p90 3.57c, max 14.61c. A 3c cut sits at the p90 and disqualifies the
# 22% worst of HIGH-eligible legs rather than gutting the tier -- while
# catching cases like a 3-book batter_walks prop whose books spanned 14.6c and
# was labelled HIGH purely because three of them showed up.
MAX_HIGH_DISPERSION = 0.03


def _confidence(min_books: int = 99, has_one_sided: bool = False,
                corr_games: int = 99, guessed_prob: bool = False,
                dispersion: float | None = None) -> str:
    """Trust label from concrete signals.

    `dispersion` is max-min across the books that priced the leg. Book COUNT
    alone cannot separate three books agreeing within half a cent from three
    books six cents apart, and only the first is a consensus worth calling
    HIGH. None means unmeasurable -- a single book, or a matched file written
    before dispersion was recorded -- and carries no penalty, since absence of
    evidence is not evidence of disagreement.

    LOW  = leans on a one-sided (Over-only soccer) estimate, a guessed flash
           prob, or a correlation lift measured on < 20 games.
    HIGH = every leg two-sided and confirmed by >= 3 books, no guesses.
    MED  = everything else (e.g. two-sided but single-book, or a solid
           correlation sample completed with a decent leg).
    """
    if has_one_sided or guessed_prob or corr_games < 20:
        return "LOW"
    if min_books >= 3 and corr_games >= 40:
        if dispersion is not None and dispersion > MAX_HIGH_DISPERSION:
            return "MED"      # enough books, but they do not agree
        return "HIGH"
    return "MED"


def _risk_score(p: Play) -> float:
    return p.ev * _CONF_WEIGHT.get(p.confidence, 0.5)


# A play whose earliest leg starts within this window is at high risk of the
# line moving (or already being locked) before you can tap it in.
NEAR_LOCK_MIN = 30


def _parse_start(st) -> "datetime.datetime | None":
    """Board start_time -> tz-aware datetime, or None if absent/unparsable."""
    if not st:
        return None
    try:
        return datetime.datetime.fromisoformat(st)
    except (ValueError, TypeError):
        return None


def _start_map() -> dict[str, "datetime.datetime"]:
    """name_key -> earliest game start (tz-aware) from the current board."""
    out: dict[str, datetime.datetime] = {}
    for r in _load_board():
        nm = r.get("player_display_name")
        t = _parse_start(r.get("start_time"))
        if t is None or not nm:
            continue
        k = name_key(nm)
        if k not in out or t < out[k]:
            out[k] = t
    return out


def _local_midnight(days_ahead: int = 1):
    """UTC datetime of local (America/Chicago) midnight `days_ahead` days out.

    days_ahead=1 is the end of tonight, 2 the end of tomorrow.

    Falls back to a fixed UTC-5 (Central Daylight) offset when the IANA tz
    database isn't installed (Windows ships without it), which is correct for
    the summer months this is used in."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/Chicago")
    except Exception:
        tz = datetime.timezone(datetime.timedelta(hours=-5))  # CDT fallback
    now_local = datetime.datetime.now(tz)
    day = now_local.date() + datetime.timedelta(days=days_ahead)
    midnight = datetime.datetime.combine(day, datetime.time(0, 0), tzinfo=tz)
    return midnight.astimezone(datetime.timezone.utc)


def _tonight_cutoff():
    """Games that START before this are 'tonight'; later ones are tomorrow."""
    return _local_midnight(1)


# How far ahead a recommendation may reach, in hours from the moment it is made.
#
# WAS LOCAL MIDNIGHT TWO DAYS OUT, NOW A ROLLING 24 HOURS (2026-10-12). The
# calendar version answered "tonight and tomorrow" no matter when it ran, so the
# 09:15 scan offered games 39 hours away and the 17:00 one 31. A rolling cap
# answers the question actually being asked -- what can be bet on in the next
# day -- and it tightens as the day goes on rather than widening.
#
# WHAT IT COSTS, measured on the live board at 2026-10-12 19:05: 452 standard
# rows inside 24 hours, 60 in the 24-48 hour band and 508 beyond 48 hours. So
# the cap gives up about an eighth of the near-term pool and excludes a
# next-week tail larger than the band between. The scans at 09:15, 12:45, 17:00
# and 20:45 each see a different 24 hours, so a game dropped by the morning run
# is offered by the evening one -- closer to its start, which is where the
# board is best priced.
#
# THE ORIGINAL REASON FOR BOUNDING THIS AT ALL still holds and is why the
# number may tighten but must never be removed: on 2026-09-01, with only "has
# it started yet" as a guard, UNDER Tre' Harris and UNDER Carnell Tate -- both
# Sept-14 games -- were the highest-probability legs on the board and became
# the partner for all three flashes at once. Such an entry ties the money up
# for two weeks, and a same-slate pair's measured lift says nothing about it.
#
# BoardLive.Recommendations.Shortlist's `@max_hours_ahead` is the same number
# for the Elixir recommender. Two definitions rather than one because they are
# two languages; if this moves, that moves, and a test in each pins it.
BET_HORIZON_H = 24


def _slate_cutoff():
    """Games starting at/after this are outside the betting horizon.

    See BET_HORIZON_H for the measurement and for why the bound exists at all.
    """
    return (datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(hours=BET_HORIZON_H))


def _in_slate(legs: list) -> list:
    """Legs whose game starts inside the betting horizon (see BET_HORIZON_H).

    A leg with no start time on the board is KEPT here -- _apply_locks already
    drops it, with a reason that names the player, and duplicating that rule
    here would only make the drop harder to explain.
    """
    smap = _start_map()
    if not smap:            # empty map = board has no start times; see
        return legs         # _apply_locks -- don't filter on nothing
    cutoff = _slate_cutoff()
    out = []
    for l in legs:
        t = smap.get(name_key(l.player))
        if t is not None and t >= cutoff:
            continue
        out.append(l)
    return out


# Best-side shifted probability a watchlist leg needs. 0.55 is roughly a
# 3-pick's per-leg breakeven at the p25 quote (FINDINGS.md §2: 56.7%), less a
# little so the list shows what is NEAR playable, not only what clears it.
WATCHLIST_MIN_P = 0.55


def section_line_shift_watchlist(top: int = 10) -> str:
    """Line-shifted standard legs, LISTED AND NOT PLAYED.

    batch_pickem/line_shift.py prices a PrizePicks line the books did not
    quote. Its backtest is close to calibrated since 2026-10-15 but mostly on
    goblin/demon rungs, not these standard lines, so these are
    shown to be watched and graded (run.snapshot_lines records them,
    `python -m batch_pickem.line_shift --calibration` grades them) -- never
    folded into TOP PLAYS, unless a person sets `line_shift_legs`.
    """
    if not MATCHED.exists() or not _board_fresh():
        return "  (no fresh match)"
    smap, cutoff = _start_map(), _slate_cutoff()
    rows = []
    with MATCHED.open(encoding="utf-8") as f:
        for line in f:
            m = json.loads(line)
            po = m.get("shift_prob_over")
            if (po is None or m.get("shift_guard") is not None
                    or (m.get("pp_tier") or "standard") != "standard"):
                continue
            t = smap.get(name_key(m.get("player") or ""))
            if smap and t is not None and t >= cutoff:
                continue
            side, p = ("OVER", po) if po >= 0.5 else ("UNDER", 1 - po)
            if p >= WATCHLIST_MIN_P:
                rows.append((p, side, m))
    out = ["  NOT PLAYS -- priced at a line the books did not quote, and being "
           "graded\n  before any of it is trusted (batch_pickem/line_shift.py)."]
    if not rows:
        out.append(f"  none at >= {WATCHLIST_MIN_P:.0%} inside the "
                   f"{BET_HORIZON_H}h horizon that passed every guard")
    for p, side, m in sorted(rows, key=lambda r: -r[0])[:top]:
        out.append(
            f"  {p:.3f} {side:<5} {m['player']} ({m.get('player_team') or '?'}, "
            f"{m['league']}) {m['pp_stat']} {m['pp_line']}  "
            f"[book {m['book_line']}, {m['shift_method']}, "
            f"{m['n_books']} book{'s' if m['n_books'] != 1 else ''}]")
    return "\n".join(out)


def _apply_paper_suppression() -> None:
    """Drop sections the PAPER RECORD has measured as losing.

    THE ONLY PLACE A MEASUREMENT CHANGES WHAT GETS RECOMMENDED, and it can only
    ever subtract. That is the repo's existing rule, from shared/alerts.py: a
    simulation may turn something off, never on. "This looks profitable in the
    record" is the claim this project has been wrong about most often -- a
    correlation lift that replicated at r = 0.027, a ranking rule that maximised
    edge by choosing the worst book, a 67.5% goblin rate that pays -41%. Losing
    is the easier thing to establish: a negative return over thirty entries is
    evidence; a positive one is a coin that came up heads.

    Nothing is written down. run.paper derives the suppression from the record
    every time it is asked, so it cannot outlive the evidence for it -- a section
    comes back on its own when its return does.

    WHY THE DROP IS ANNOUNCED IN _DROPS: a play vanishing from TOP PLAYS with no
    reason given is indistinguishable from the model not finding one, and this
    report's whole design is that the absence of a recommendation says WHY.
    """
    try:
        from run.paper import suppressed_sections
    except Exception:  # noqa: BLE001 -- the report must never fail over this
        return
    try:
        sup = {d["section"] for d in suppressed_sections()
               if d.get("source") == "batch"}
    except Exception:  # noqa: BLE001 -- an unreadable record suppresses nothing
        return
    if not sup:
        return
    before = len(_PLAYS)
    kept = [p for p in _PLAYS if p.section not in sup]
    for p in _PLAYS:
        if p.section in sup:
            _bump(_DROPS.setdefault("reasons", {}),
                  f"section {p.section} is suppressed: the paper record has it "
                  f"losing (python -m run.paper --sections)")
    _PLAYS[:] = kept
    if before != len(kept):
        print(f"suppressed {before - len(kept)} play(s) from measured-losing "
              f"section(s): {', '.join(sorted(sup))}")


def _apply_locks(tonight_only: bool = False) -> None:
    """Drop already-locked plays and annotate the rest with minutes-to-lock.

    An entry can't be placed once its EARLIEST leg's game starts, so the
    binding time is the soonest-starting leg. Plays past that are removed;
    plays inside NEAR_LOCK_MIN are kept but flagged by the display. When
    tonight_only, also drop plays whose earliest game starts after tonight.

    Every removal is tallied in _DROPS so an empty TOP PLAYS block can say
    WHY it is empty -- a silent drop here reads identically to 'no edge
    today', which is the opposite of what it means."""
    _DROPS.clear()
    _DROPS["built"] = len(_PLAYS)
    if not _board_fresh():
        # Every start time here belongs to a slate that has already played, so
        # the per-leg rules below would all fire and report "already locked" --
        # which is literally true and completely misleading. Name the real
        # cause instead: on 2026-09-03 that one line would have said "the
        # scrape failed" rather than "no edge tonight".
        _DROPS["reasons"] = {
            f"board is {_board_age_str()} (stale) -- lock times are from a "
            f"slate that already played": len(_PLAYS)}
        _PLAYS.clear()
        return
    smap = _start_map()
    if not smap:
        _DROPS["reasons"] = {"board has no usable start times": len(_PLAYS)}
        return
    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = _tonight_cutoff() if tonight_only else None
    slate = _slate_cutoff()
    reasons: dict[str, int] = {}
    survivors = []
    for p in _PLAYS:
        keys = [name_key(pl) for pl in p.players]
        missing = [pl for pl, k in zip(p.players, keys) if k not in smap]
        if missing:
            # A leg whose player is absent from TODAY'S board cannot be tapped
            # in at all. Previously such legs were silently skipped when
            # computing the lock time, so a play built on yesterday's matched
            # data survived and was reported as live.
            who = missing[0] or "(unnamed leg)"
            _bump(reasons, f"leg not on today's board: '{who}'")
            continue
        starts = [smap[k] for k in keys]
        if starts:
            earliest = min(starts)
            mins = (earliest - now).total_seconds() / 60.0
            if mins <= 1:                       # already locked -> unplaceable
                _bump(reasons, "already locked (earliest leg started)")
                continue
            latest = max(starts)
            if latest >= slate:                 # a future slate -> not today's
                _bump(reasons, f"leg starts "
                      f"{latest.astimezone().strftime('%b %d %H:%M')}, past "
                      f"the {BET_HORIZON_H}h horizon")
                continue
            # THE LATEST LEG, NOT THE EARLIEST, and the difference is the
            # whole flag. `earliest >= cutoff` only drops an entry whose FIRST
            # game is already tomorrow -- so a 3-leg with one game tonight and
            # two tomorrow survived "--tonight" untouched. Observed on
            # 2026-09-26: the top play paired Sam Leavitt (CFB, 18:30 tonight)
            # with two Indiana Fever legs starting 15:00 the NEXT DAY, and the
            # report's own "locks in 6h46m" hid it, because that line reports
            # the earliest leg too.
            #
            # An entry is tonight's only when EVERY leg is, which is exactly
            # what `latest` says -- the same quantity the slate check above
            # already uses, and this being the odd one out was the bug.
            if cutoff and latest >= cutoff:     # a leg lands tomorrow -> skip
                _bump(reasons, "a leg starts after tonight (--tonight)")
                continue
            p.locks_in_min = mins
        survivors.append(p)
    _DROPS["reasons"] = reasons
    _PLAYS[:] = survivors


def _bump(counts: dict[str, int], key: str) -> None:
    counts[key] = counts.get(key, 0) + 1


def _leg_placeable(player: str, smap: dict, now) -> bool:
    """True when a leg on `player` can still be tapped into THIS slate.

    Deliberately mirrors _apply_locks' rule (missing from the board, the game
    already started, or the game belongs to a future slate), so a lineup ranked
    with this cannot be deleted later for a reason that was visible while
    ranking.
    """
    t = smap.get(name_key(player))
    if t is None:                     # not on today's board -> nothing to tap
        return False
    if t >= _slate_cutoff():          # weeks out -- see _slate_cutoff
        return False
    return (t - now).total_seconds() / 60.0 > 1


# Leagues where the player's participation is NOT confirmed at report time
# (soccer lineups post ~1h pre-match, esports rosters can sub, etc.) -> a leg
# can void/refund if the player doesn't play. Not a loss, but it wrecks a
# carefully-built entry. MLB is absent here: its legs are confirmed starters.
_DNP_LEAGUES = {"WORLD CUP", "SOCCER", "TENNIS", "Dota2", "LoL", "CS2",
                "VAL", "COD", "R6", "WNBA", "NFL", "NBA", "NHL"}


def _dnp_note(league: str, n_books) -> str:
    """DNP-risk tag for a leg, strongest on the signal that caught Kone:
    a soccer player priced by only one book is usually a rotation/fringe
    player who may not start."""
    if league not in _DNP_LEAGUES:
        return ""
    if league in {"WORLD CUP", "SOCCER"}:
        return "!DNP: 1-book, confirm he STARTS" if (n_books or 0) <= 1 \
            else "confirm in starting XI"
    if league in {"Dota2", "LoL", "CS2", "VAL", "COD", "R6"}:
        return "confirm not subbed"
    return "confirm active"


def _notes(*parts: str) -> str:
    return "; ".join(p for p in parts if p)


def _app_leg(side: str, player: str, stat: str, line, team: str = "",
             note: str = "") -> str:
    """App-ready leg: player name first (search), then MORE/LESS in
    PrizePicks' own wording, then line + stat. Copy-paste friendly."""
    direction = "MORE" if side.lower() == "over" else "LESS"
    tag = f" ({team})" if team else ""
    extra = f"  [{note}]" if note else ""
    return f"{player}: {direction} {line} {stat}{tag}{extra}"


def _load_board() -> list[dict]:
    """The scraped board, or [] when there is not one.

    NO BOARD IS AN ANSWER, NOT A CRASH. This raised FileNotFoundError on a
    missing file, which every caller inherited -- including
    `_format_fair_pairs_mlb`, whose job is to format a HEADER and which
    therefore could not run at all without a scrape sitting on disk. Found by
    standing the test suite up on a clean checkout, where `data/` is
    gitignored and nothing exists yet.

    Callers already treat an empty board as "nothing to say" (`_flash_info`
    returns None, `_model_legs` returns []), so [] is the shape they want.
    Freshness is a separate question and stays with `_board_fresh`.
    """
    if not BOARD.exists():
        return []
    with BOARD.open(encoding="utf-8") as f:
        return [json.loads(l) for l in f]


def _fresh_book_legs() -> list:
    """Book-priced legs, but only from TODAY's match data.

    These are the 'third leg' candidates that complete same-team pairs into
    legal 3-picks. Drawn from stale match data they name players whose games
    have already finished, which silently invalidated the whole entry.
    """
    if not _matched_fresh() or not _board_fresh():
        # A fresh match against a STALE board is the trap: matched_latest.jsonl
        # gets rewritten on time, but every PrizePicks line in it came from a
        # slate that has already played. Both files have to be current.
        return []
    return sorted(load_legs(), key=lambda l: l.prob, reverse=True)


# ---------- Model-priced third legs ----------
#
# Once the Odds API quota is gone every run is --free, _fresh_book_legs() is
# empty, and a same-team pair has NO legal third leg (2+ team rule) -- so the
# report produces nothing at all no matter how strong the pairs are. These legs
# fill that gap from our own PA-adjusted distribution model instead of a book.
#
# The model is only trusted here inside the envelope its validation actually
# covers (55 confirmed-lineup hitters, 2026-07-07): signed bias +0.4%, mean
# absolute error 4.0% vs the sharp devig. Hence the filters below.

# Confirmed HITTERS only. Pitcher props go through line_probability() with no
# workload adjustment at all -- price_tiers itself flags them lower confidence,
# and they were never part of the bias validation.
MODEL_SOURCE_OK = "hitter_pa_adj"

MODEL_MIN_GAMES = 20        # distribution.MIN_GAMES (10) is the floor for a
                            # fit to exist; 20 is the floor for betting one.
MODEL_MAX_EMP_GAP = 0.10    # |model - empirical| above this = role change /
                            # call-up the season aggregate misprices.

# Selection-bias haircut. We take the BEST leg out of a few hundred candidates,
# and the argmax of a noisy estimate is biased high by roughly the noise scale
# -- so subtract one unit of the model's measured residual error (4.0%) rather
# than betting the raw number.
MODEL_PROB_HAIRCUT = 0.04

# PrizePicks sets standard-tier lines near a coin flip, so a model claiming a
# huge edge on one is far more likely to be a data artifact than a real 25-point
# mispricing. Use such legs, but only at a probability we would defend.
MODEL_PROB_CAP = 0.70


def _model_legs(date: str) -> list:
    """Third-leg candidates priced by our own model instead of a sportsbook.

    Standard tier only: demon/goblin payout mechanics are still unmodeled
    (README Stage 4), and a completion is submitted at the standard 5x anyway.

    Returns Legs marked source="model" so every downstream display can say the
    probability is ours, not the market's, and so the entry is forced to LOW
    confidence -- these rank below any real book-anchored entry.
    """
    from batch_pickem.price_tiers import price_board

    if not _board_fresh():
        _MODEL_NOTE["text"] = (f"model legs unavailable: board is "
                               f"{_board_age_str()} (stale)")
        return []
    board = [r for r in _load_board() if r.get("league") == "MLB"]
    if not board:
        return []
    try:
        lu = fetch_lineups(date)
    except Exception as e:
        _MODEL_NOTE["text"] = f"model legs unavailable: lineups failed ({e})"
        return []
    # book_idx is deliberately EMPTY: this path only runs when the matched file
    # is stale, and cross-checking against a slate that already played would
    # attach a book probability from the wrong game.
    try:
        priced = price_board(board, MLBStats(), lu, {})
    except Exception as e:
        _MODEL_NOTE["text"] = f"model legs unavailable: pricing failed ({e})"
        return []

    # A leg whose game has already started cannot complete anything. Without
    # this the highest-probability candidate is often an afternoon game that is
    # already underway by the 5PM run: _complete_pair takes it, _apply_locks
    # then kills the whole entry, and the next-best LIVE leg never gets its
    # chance. Same >1 minute threshold _apply_locks uses, so nothing is dropped
    # here that would have survived there.
    smap = _start_map()
    now = datetime.datetime.now(datetime.timezone.utc)

    def _live(player: str) -> bool:
        t = smap.get(name_key(player))
        return t is not None and (t - now).total_seconds() > 60

    legs = []
    considered = unstable = too_close = started = 0
    for p in priced:
        if p.tier != "standard" or p.source != MODEL_SOURCE_OK:
            continue
        considered += 1
        if not _live(p.player):
            started += 1
            continue
        if p.n_games < MODEL_MIN_GAMES or p.model_emp_gap > MODEL_MAX_EMP_GAP:
            unstable += 1
            continue
        prob = min(p.model_prob - MODEL_PROB_HAIRCUT, MODEL_PROB_CAP)
        if prob <= 0.50:      # no better than the fair-coin assumption it
            too_close += 1    # would replace -> not worth the model risk
            continue
        legs.append(Leg(
            league="MLB", player=p.player, team=(p.team or "").upper(),
            stat=p.stat, line=p.pp_line, side=p.side, prob=round(prob, 4),
            n_books=0, source="model", opp=p.opp))
    legs.sort(key=lambda l: l.prob, reverse=True)
    _MODEL_NOTE["text"] = (
        f"Model third legs: {len(legs)} usable of {considered} standard-tier "
        f"confirmed-hitter props ({started} already started, {unstable} too few "
        f"games / unstable, {too_close} within the {MODEL_PROB_HAIRCUT:.0%} "
        f"haircut of a coin flip). Shown p = model probability - "
        f"{MODEL_PROB_HAIRCUT:.0%}, "
        f"capped at {MODEL_PROB_CAP:.0%}; these are OUR estimates, not market "
        f"prices, and force the entry to LOW confidence.")
    return legs


_MODEL_NOTE = {"text": ""}
_POOL_CACHE: dict = {}


def _third_leg_pool(date: str) -> list:
    """Every candidate third leg, best evidence first: real book legs, then
    model-priced ones. Book legs win whenever they exist, so a funded run
    behaves exactly as before and the model only fills a vacuum.

    Priced once per run -- price_board walks the whole MLB board.
    """
    if "legs" not in _POOL_CACHE:
        book = _fresh_book_legs()
        model = _model_legs(date) if not book else []
        # Slate-filtered here rather than at each call site: a completion leg
        # from a game two weeks out locks up the whole entry (see _slate_cutoff).
        _POOL_CACHE["legs"] = _in_slate(book + model)
    return _POOL_CACHE["legs"]


# ---------- Section 1 ----------

def section_edges() -> str:
    if not _board_fresh():
        return (f"\n  SKIPPED: the PrizePicks board is {_board_age_str()}, so "
                f"every line\n"
                f"  below would be from a slate that has already played -- "
                f"even though\n"
                f"  the book quotes matched against it are current. "
                f"Re-scrape and re-run.")
    if not _matched_fresh():
        age = (f"{(time.time() - MATCHED.stat().st_mtime) / 3600:.1f}h old"
               if MATCHED.exists() else "MISSING")
        return (f"\n  SKIPPED: match data is {age} (not from today), so every\n"
                f"  book-priced leg belongs to a slate that has already played.\n"
                f"  Re-run without --free to refresh it (costs Odds API quota).")
    buf = io.StringIO()
    with redirect_stdout(buf):
        recs = corr_bets.recommend(in_slate=_in_slate)
        kinds = {"same_game_2": "SAME-GAME CORRELATED 2-PICKS",
                 "team_stack_3": "TEAM-STACK 3-PICKS",
                 "cross_game_2": "CROSS-GAME MISPRICING 2-PICKS"}
        for kind, title in kinds.items():
            subset = [s for s in recs if s.kind == kind][:5]
            print(f"\n--- {title} ---")
            if not subset:
                print("  none found")
            for i, s in enumerate(subset, 1):
                print(corr_bets.fmt(s, i))
    # structured plays for the summary: every edge slip, +EV or not, so the
    # TOP PLAYS block can always fall back to a best-available 3 on a flat day
    for s in recs:
        min_books = min((l.get("n_books", 0) for l in s.legs), default=0)
        one_sided = any(l.get("one_sided") for l in s.legs)
        # An entry is only as trustworthy as its shakiest leg, so take the
        # WORST dispersion, not the average. Legs with None (single book) are
        # skipped rather than counted as zero -- see _confidence.
        leg_disp = [l.get("dispersion") for l in s.legs
                    if l.get("dispersion") is not None]
        worst_disp = max(leg_disp) if leg_disp else None
        _PLAYS.append(Play(
            ev=s.ev_full_mult, section="edge", n_legs=len(s.legs),
            breakeven=s.breakeven_mult,
            legs=[_app_leg(l["side"], l["player"], l["stat"], l["line"], l["team"],
                           note=_notes("1-sided" if l.get("one_sided") else "",
                                       _dnp_note(l.get("league", ""), l.get("n_books"))))
                  for l in s.legs],
            players=[l["player"] for l in s.legs],
            confidence=_confidence(min_books=min_books, has_one_sided=one_sided,
                                   dispersion=worst_disp)))
    return buf.getvalue()


# ---------- Section 2 ----------

def section_fair_line_correlation(date: str, top: int = 10) -> str:
    """Same-team MLB pairs ranked by measured lift, legs assumed fair (50%).

    Covers props with no sportsbook reference. joint = 0.25 * lift, so at the
    standard 3x an entry needs lift > 1.33 to be +EV -- the report says so
    per line rather than pretending.
    """
    api = MLBStats()
    lu = fetch_lineups(date)
    lu2 = fetch_lineups(
        (datetime.date.fromisoformat(date) + datetime.timedelta(days=1)).isoformat())
    confirmed = lambda n: lu.hitter(n) or lu2.hitter(n)

    # board legs: standard tier, modellable stat, confirmed starter, upcoming
    legs: list[Leg] = []
    seen = set()
    for r in _load_board():
        if r.get("league") != "MLB" or (r.get("tier") or "standard") != "standard":
            continue
        stat = (r.get("stat_type") or "").lower()
        if stat not in STAT_EXTRACTORS:
            continue
        name = r.get("player_display_name") or ""
        key = (name, stat, r.get("line_score"))
        if key in seen or not confirmed(name):
            continue
        seen.add(key)
        for side in ("over",):  # fair-line ranking: use overs (unders mirror)
            legs.append(Leg(league="MLB", player=name,
                            team=(r.get("player_team") or "").upper(),
                            stat=r.get("stat_type"), line=float(r["line_score"]),
                            side=side, prob=0.5, n_books=0))

    book_over = _book_over_probs()  # real devig marginals where MLB is matched
    pairs = []
    for a, b in combinations(legs, 2):
        if a.team != b.team or a.player == b.player:
            continue
        # Shared history gates the pair; its magnitude does not price it.
        # Split-half r = 0.027 -- see corr_bets.pooled_same_team_lift.
        pj = pair_joint(api, a, b, min_shared=25)
        if pj is None:
            continue
        measured, n = pj
        lift, pooled_n = pooled_same_team_lift(api, a.stat, a.side, b.stat, b.side)
        if lift <= 1.05:
            continue
        # anchor on real book marginals when matched; else assume 50%-each
        joint, anchored = _anchor_joint(book_over, lift, 0.25 * lift,
                                        a.player, a.stat, a.line,
                                        b.player, b.stat, b.line,
                                        a.side, b.side)
        pairs.append((lift, pooled_n, joint, a, b, anchored, measured, n))
    pairs.sort(reverse=True, key=lambda x: x[0])

    # Same-team pairs can't be submitted alone (2+ team rule): every entry
    # needs a third leg from another team, so report COMPLETED 3-picks.
    return _format_fair_pairs_mlb(pairs, top, _third_leg_pool(date))


def _format_fair_pairs_mlb(pairs, top, book_legs) -> str:
    flash = _flash_info()

    # Both numbers DERIVED from the priced table rather than typed. They read
    # "the standard 5x" and "Breakeven joint = 0.200" -- a statement about what
    # PrizePicks pays that contradicted payouts.py, in the part of the report a
    # reader trusts precisely because they are not re-deriving the EV.
    mult = entry_multiplier(3, 0)
    lines = ["--- MLB (PA-adjusted, confirmed starters) ---",
             "    Same-team pairs need a 3rd leg from another team (2+ team rule);",
             f"    entries below are complete 3-picks at the standard {mult:g}x. "
             f"Breakeven",
             f"    joint = {1.0 / mult:.3f}; only play if the app displays >= the "
             f"breakeven mult.\n"]
    if not pairs:
        lines.append("  no qualifying pairs (need pooled lift > 1.05 for the "
                     "stat combo, on 25+ shared games for the pair)")
    for lift, n, joint, a, b, anchored, measured, pair_n in pairs[:top]:
        best_third = next((t for t in book_legs
                           if _eligible_third(t, a.team, [a.player, b.player])), None)
        # completion = (ev, j3, display_desc, weak, app_leg_str, player)
        completions = []
        if best_third:
            j3 = joint * best_third.prob
            src = "MODEL" if getattr(best_third, "source", "book") == "model" else ""
            completions.append((
                j3 * mult - 1.0, j3,
                f"{src}{' ' if src else ''}{best_third.side.upper()} "
                f"{best_third.player} ({best_third.team}) "
                f"{best_third.stat} {best_third.line} p={best_third.prob:.3f}",
                _third_is_weak(best_third),
                _app_leg(best_third.side, best_third.player, best_third.stat,
                         best_third.line, best_third.team,
                         note=_third_leg_note(best_third)),
                best_third.player, ""))  # last field = flash_player (none)
        if flash and flash["team"] != a.team:
            j3 = joint * flash["prob"]
            completions.append((
                j3 * mult - 1.0, j3,
                f"flash {flash['player']} {flash['stat']} -> {flash['line']} p={flash['prob']:.2f}",
                True, flash["app"], flash["player"], flash["player"]))
        completions.sort(reverse=True, key=lambda c: c[0])
        tag = " (book-anchored)" if anchored else ""
        lines.append(
            f"  pooled lift {lift:.2f}x ({n} pair-games) "
            f"[this pair measured {measured:.2f}x on {pair_n} gms -- shown for "
            f"reference, NOT used: pair-specific lifts do not replicate], "
            f"pair joint={joint:.3f}{tag}:\n"
            f"      OVER {a.player} ({a.team}) {a.stat} {a.line}\n"
            f"      OVER {b.player} ({b.team}) {b.stat} {b.line}")
        if not completions:
            # Same wording as the provider sections: a bare pair is NOT an
            # entry (2+ team rule), so say that rather than printing two legs
            # that look placeable.
            lines.append("      (no legal 3rd-team leg available to complete)")
        for ev, j3, desc, _weak, _app, _pl, _fp in completions:
            lines.append(f"      + {desc}\n"
                         f"        => P(all 3)={j3:.3f}  EV@{mult:g}x={ev:+.1%}  "
                         f"breakeven {1/j3:.2f}x")
        # structured play: best completion of this pair (+EV or not)
        if completions:
            ev, j3, desc, weak, app, comp_player, flash_pl = completions[0]
            # book-anchored pairs use real devig marginals -> can be MED even at
            # small samples; unanchored (assumed-50%) or weak completion -> LOW
            conf = "LOW" if (weak or (not anchored and n < 20)) else "MED"
            _PLAYS.append(Play(
                ev=ev, section="corr-MLB", n_legs=3, breakeven=1 / j3,
                legs=[_app_leg("over", a.player, a.stat, a.line, a.team),
                      _app_leg("over", b.player, b.stat, b.line, b.team),
                      app],
                players=[a.player, b.player, comp_player], confidence=conf,
                flash_player=flash_pl))
    return "\n".join(lines)


def section_provider_correlation(date: str) -> str:
    """Fair-line correlation for every sport with a data provider (non-MLB).

    Providers hit different hosts (stats.wnba.com, opendota, leaguepedia,
    github), so we fetch them CONCURRENTLY and overlap the network/rate-limit
    waits -- the slowest provider becomes the wall-clock cost instead of the
    sum. Formatting stays sequential (single-threaded _PLAYS append).

    A provider failing (source down, no coverage today) degrades to a note --
    and a new sport added to PROVIDERS shows up here automatically.
    """
    from concurrent.futures import ThreadPoolExecutor

    from batch_pickem.corr_providers import PROVIDERS

    board = _load_board()
    book_legs = _third_leg_pool(date)
    flash = _flash_info()
    book_over = _book_over_probs()  # (name_key, stat, line) -> devig P(over)
    results: dict[str, object] = {}
    with ThreadPoolExecutor(max_workers=max(1, len(PROVIDERS))) as ex:
        futs = {ex.submit(prov.top_pairs, board, date): prov for prov in PROVIDERS}
        for fut, prov in futs.items():
            try:
                results[prov.league] = fut.result()
            except Exception as e:  # captured; reported per provider below
                results[prov.league] = e

    lines = []
    for prov in PROVIDERS:
        lines.append(f"\n--- {prov.league} ---")
        res = results.get(prov.league)
        if isinstance(res, Exception):
            lines.append(f"  provider unavailable: {type(res).__name__}: {res}")
            continue
        picks = res or []
        if not picks:
            # NOT A FAILURE, and for WNBA it is the measured answer. Pooled over
            # 2,102 teammate pairs the same-team lift is 0.998x -- teammates
            # share possessions, so one player's big night partly comes at
            # another's expense, the opposite of MLB where runs lift everyone.
            # An empty section that reads like a broken feed invites someone to
            # "fix" it back into selecting the luckiest pair.
            extra = (" -- pooled WNBA same-team lift measures ~1.0x, so no "
                     "correlation edge exists to find; see "
                     "WNBAProvider._pooled_lift"
                     if prov.league == "WNBA" else "")
            lines.append("  no qualifying pairs today (pooled lift > 1.05 with "
                         f"enough pairs){extra}")
            continue
        for p in picks:
            pair_players = [_player_of(p.a_desc), _player_of(p.b_desc)]
            dnp = _dnp_note(p.league, None)
            # Re-anchor the pair probability on real devigged book marginals
            # where the legs are matched (WNBA). The game-log lift stays; only
            # the 50%-each level assumption is replaced. This is what stops the
            # model from stacking two sub-50% overs as if they were coin flips.
            joint, anchored = _book_anchored_joint(p, book_over)
            pair_note = " (book-anchored)" if anchored else ""
            # A WHOLE-NUMBER LINE CAN PUSH, and the report used to say
            # "pushable legs: 0/603" while the top play contained `Rebounds 7`
            # -- that counter belongs to the edge path and never saw these legs.
            # A push voids the leg and re-prices the entry one rung down, so it
            # is neither a win nor a loss; saying nothing told the operator
            # there was no push risk.
            if getattr(p, "pushable", False):
                pair_note += (f" [PUSH RISK: "
                              + ", ".join(
                                  f"{name} {rate:.0%}" for name, rate in
                                  ((_player_of(p.a_desc), p.a_push),
                                   (_player_of(p.b_desc), p.b_push)) if rate)
                              + "]")
            pair_app = [_provider_desc_to_app(p.a_desc, dnp),
                        _provider_desc_to_app(p.b_desc, dnp)]
            if p.kind == "opponents":
                # tennis: opponents in one match -> a legal 2-pick on its own
                mult2 = entry_multiplier(2, 0)
                ev2 = mult2 * joint - 1.0
                lines.append(f"  lift {p.lift:.2f}x ({p.n} matches)  pair joint={joint:.3f}"
                             f"{pair_note}  EV@{mult2:g}x={ev2:+.1%}  "
                             f"breakeven {1 / joint:.2f}x")
                lines.append(f"      {p.a_desc}")
                lines.append(f"      {p.b_desc}")
                if p.note:
                    lines.append(f"      note: {p.note}")
                _PLAYS.append(Play(
                    ev=ev2, section=f"corr-{p.league}", n_legs=2, breakeven=1 / joint,
                    legs=pair_app, players=pair_players,
                    confidence="MED" if p.n >= 40 else "LOW", note=p.note))
                continue
            # same-team pair -> complete with the best real 3rd-team edge leg
            mult3 = entry_multiplier(3, 0)
            fair_ev = mult3 * (joint * 0.5) - 1.0
            # POOLED lift, with the pair's own measurement shown beside it so
            # the gap is visible. `p.n` is now the number of PAIRS averaged, not
            # games -- see WNBAProvider._pooled_lift for why pair-specific lifts
            # are not priced (split-half r = 0.027).
            meas = (f"; this pair measured {p.measured_lift:.2f}x on "
                    f"{p.measured_n} shared games but pair-specific lifts do "
                    f"not replicate" if getattr(p, "measured_n", 0) else "")
            lines.append(f"  pooled lift {p.lift:.2f}x ({p.n} pairs{meas})  "
                         f"pair joint={joint:.3f}"
                         f"{pair_note}  (fair-third EV@{mult3:g}x {fair_ev:+.1%})")
            lines.append(f"      {p.a_desc}")
            lines.append(f"      {p.b_desc}")
            if p.note:
                lines.append(f"      note: {p.note}")
            done = _complete_pair(f"corr-{p.league}", joint, p.n, pair_app,
                                  pair_players, p.a_team, book_legs, flash)
            if done:
                ev, j3, app = done
                lines.append(f"      + {app}\n"
                             f"        => P(all 3)={j3:.3f}  EV@{mult3:g}x={ev:+.1%}  "
                             f"breakeven {1 / j3:.2f}x")
            else:
                lines.append("      (no legal 3rd-team leg available to complete)")
    return "\n".join(lines)


def _player_of(desc: str) -> str:
    """Extract a player name from a leg description like
    'OVER Julie Allemand (TOR) Rebs+Asts 10' -> 'Julie Allemand'."""
    d = desc.replace("OVER ", "").replace("UNDER ", "").strip()
    return d.split(" (")[0] if " (" in d else " ".join(d.split()[:2])


BOOK_LINE_TOLERANCE = 0.5  # how far the book's line may be from the PP line and
                           # still give a trustworthy P(over) for that PP line


def _book_over_probs() -> dict:
    """(name_key, stat_lower) -> list of (book_line, devig P(over)).

    The book usually prices only one line per player/stat; PrizePicks offers a
    whole ladder. We keep the actual book line(s) so the lookup can require the
    PP line to be within tolerance (a devig is only valid AT the book's line,
    not extrapolated a ladder away)."""
    out: dict = {}
    path = MATCHED
    if not path.exists() or not _matched_fresh() or not _board_fresh():
        # Stale devigs describe a slate that has already played; Section 2 then
        # falls back to its honest fair-line (50%) assumptions instead of
        # book-anchoring against yesterday's prices.
        return out
    seen: set = set()
    with path.open(encoding="utf-8") as f:
        for line in f:
            m = json.loads(line)
            if m.get("fair_prob_over") is None or m.get("book_line") is None:
                continue
            key = (name_key(m["player"]), (m.get("pp_stat") or "").lower())
            entry = (float(m["book_line"]), float(m["fair_prob_over"]))
            dedup = (key, entry[0])
            if dedup in seen:
                continue
            seen.add(dedup)
            out.setdefault(key, []).append(entry)
    return out


def _book_prob(book_over: dict, player: str, stat: str, pp_line: float,
               side: str = "over"):
    """Devigged P(`side` hits) for a leg, or None if the book cannot price it.

    Was: return P(over) whenever the book's line sat within 0.5 of the PP line.
    That tolerance only ever admitted one situation -- a whole PP line against a
    half-point book line (measured: 37 legs, and zero cases of a half-point PP
    line matched half-off) -- and in that situation the book prices exactly ONE
    side of the PP line. Handing back P(over) regardless overstated the far side
    by the full push probability: Ryan Gusto's PP over 4.0 was being priced at
    the book's P(K >= 4) = 54.5% when the event is P(K >= 5).

    pushes.exact_side_prob does the correspondence and returns None for the side
    the book cannot speak to, which is the honest answer -- callers already fall
    back when a leg is unpriced.
    """
    entries = book_over.get((name_key(player), (stat or "").lower()))
    if not entries:
        return None
    bl, po = min(entries, key=lambda e: abs(e[0] - pp_line))
    if abs(bl - pp_line) > BOOK_LINE_TOLERANCE:
        return None
    return exact_side_prob(pp_line, side, bl, po, stat)


def _anchor_joint(book_over: dict, lift: float, fallback: float,
                  a_player, a_stat, a_line, b_player, b_stat, b_line,
                  a_side: str = "over", b_side: str = "over"):
    """joint = P(a) * P(b) * lift (capped at min marginal) using real devigged
    book marginals; falls back to `fallback` when a leg isn't priced at its
    line. Returns (joint, anchored?).

    Both current callers build OVER legs only, so the sides default to over --
    but they are passed explicitly now, because _book_prob's answer depends on
    the side whenever the PP line is a whole number.
    """
    pa = _book_prob(book_over, a_player, a_stat, a_line, a_side)
    pb = _book_prob(book_over, b_player, b_stat, b_line, b_side)
    if pa is None or pb is None:
        return fallback, False
    return round(min(pa * pb * lift, min(pa, pb)), 4), True


def _book_anchored_joint(p, book_over: dict) -> tuple[float, bool]:
    """Book-anchor a provider PairPick's joint (see _anchor_joint)."""
    return _anchor_joint(book_over, p.lift, p.joint,
                         p.a_player, p.a_stat, p.a_line,
                         p.b_player, p.b_stat, p.b_line,
                         getattr(p, "side", "over"), getattr(p, "side", "over"))


def _provider_desc_to_app(desc: str, note: str = "") -> str:
    """Provider descs have a fixed shape: 'SIDE player (team) stat line'."""
    try:
        side, rest = desc.split(" ", 1)
        player = rest.split(" (")[0]
        team = rest.split("(", 1)[1].split(")", 1)[0] if "(" in rest else ""
        after = rest.split(")", 1)[1].strip() if ")" in rest else rest
        stat, line = after.rsplit(" ", 1)
        return _app_leg(side, player, stat, line, team, note=note)
    except (ValueError, IndexError):
        return desc  # fall back to the raw desc if the shape is unexpected


def _flash_reject_reason(r: dict) -> str:
    """Why this flash/discount row can't be used as an entry leg ("" = usable).

    Two ways a flash row is unplaceable even though it sits on the board:

      * no player name. The app is searched BY NAME, so a blank name cannot be
        tapped in -- and because such a leg is also absent from _start_map,
        every entry built on it is silently dropped by _apply_locks later.
      * it belongs to a future slate. Season-opener promos (e.g. an NFL Week 1
        line carried in August) are real, but pairing one with tonight's
        correlated pair locks the entry up for weeks and the pair's measured
        lift says nothing about it.
    """
    if not (r.get("player_display_name") or "").strip():
        return (f"{r.get('league')} {r.get('stat_type')} -> "
                f"{r.get('flash_sale_line_score')}: row has no player name "
                f"(nothing to search for in the app)")
    who = f"{r.get('player_display_name')} ({r.get('league')} {r.get('stat_type')})"
    t = _parse_start(r.get("start_time"))
    if t is None:
        return f"{who}: no parsable start time"
    now = datetime.datetime.now(datetime.timezone.utc)
    if (t - now).total_seconds() <= 60:
        return f"{who}: already locked"
    if t >= _slate_cutoff():
        return (f"{who}: starts {t.astimezone().strftime('%b %d %H:%M')}, "
                f"past the {BET_HORIZON_H}h horizon")
    return ""


def _usable_flashes() -> list[dict]:
    """Board flash/discount rows that can actually be tapped in tonight.

    Rejected rows are recorded in _FLASH_REJECTS with the reason so the report
    can say 'there was a flash but it was unusable' instead of behaving as if
    the board had none.
    """
    _FLASH_REJECTS.clear()
    out = []
    for r in _load_board():
        if not r.get("is_discounted"):
            continue
        reason = _flash_reject_reason(r)
        if reason:
            _FLASH_REJECTS.append(reason)
        else:
            out.append(r)
    return out


def _flash_info():
    """The board's first usable flash/discount line as a structured dict."""
    flashes = _usable_flashes()
    if not flashes:
        return None
    fl = flashes[0]
    return {"player": fl.get("player_display_name"),
            "team": (fl.get("player_team") or "").upper(),
            "stat": fl.get("stat_type"), "line": fl.get("flash_sale_line_score"),
            "prob": FLASH_DEFAULT_PROB,
            "app": _app_leg("over", fl.get("player_display_name"), fl.get("stat_type"),
                            fl.get("flash_sale_line_score"), note="FLASH")}


def _eligible_third(t, pair_team: str, pair_players: list) -> bool:
    """Is this leg a legal, independent completion of a same-team pair?

    Legal: a different team, satisfying PrizePicks' 2+ team rule, and not a
    player already in the pair. Independent: not from the SAME GAME either --
    the opposing team's leg is legal but correlated with the pair, and
    joint = pair x third silently assumes it is not.
    """
    return (t.team != pair_team
            and t.player not in pair_players
            and (getattr(t, "opp", "") or "") != pair_team)


def _third_leg_note(t) -> str:
    """Display note for a completion leg -- model legs say so out loud."""
    if getattr(t, "source", "book") == "model":
        return f"MODEL p={t.prob:.2f} (no book price)"
    return _notes("1-sided" if t.one_sided else "",
                  _dnp_note(t.league, t.n_books))


def _third_is_weak(t) -> bool:
    """Weak = the probability is an estimate, not a two-sided market devig.
    Forces the completed entry to LOW confidence."""
    return bool(t.one_sided) or getattr(t, "source", "book") == "model"


def _complete_pair(section, pair_joint, sample_n, pair_app_legs, pair_players,
                   pair_team, book_legs, flash, mult: float | None = None):
    """Complete a same-team correlated pair with the best 3rd-team leg (a book
    edge leg or a flash), append the resulting 3-pick Play if +EV, and return
    (ev, j3, completion_app_leg) for the report -- or None if no legal 3rd.

    This is what the MLB fair-line section does; providers now use it too so a
    strong WNBA/Dota pair isn't under-rated by assuming a coin-flip third.

    `mult` defaults to the PRICED TABLE, not to a literal. It was 5.0 -- a
    number that appears nowhere in payouts.py, left from before POWER_MULT[3]
    was corrected to 6.0 against a captured wager, and still visible in the
    stale half of the IMPLIED_GOBLIN_PROB derivation ("fair 8x, pays 5x").
    Sections 1 and 3 read the table, so the report was ranking Section 2's
    entries against theirs on EVs computed from different payouts -- one unit
    of joint apart, which is 17 to 25 points on a real 3-pick. Whether 6.0 is
    the right number is payouts.py's question to answer once; it must not be
    answered differently in three places."""
    mult = entry_multiplier(3, 0) if mult is None else mult
    completions = []  # (ev, j3, app_leg, weak, comp_player, flash_player)
    third = next((t for t in book_legs
                  if _eligible_third(t, pair_team, pair_players)), None)
    if third:
        j3 = pair_joint * third.prob
        completions.append((
            j3 * mult - 1.0, j3,
            _app_leg(third.side, third.player, third.stat, third.line, third.team,
                     note=_third_leg_note(third)),
            _third_is_weak(third), third.player, ""))
    if flash and flash["team"] != pair_team and flash["player"] not in pair_players:
        j3 = pair_joint * flash["prob"]
        completions.append((j3 * mult - 1.0, j3, flash["app"], True,
                            flash["player"], flash["player"]))
    if not completions:
        return None
    completions.sort(reverse=True, key=lambda c: c[0])
    ev, j3, app, weak, comp_player, flash_pl = completions[0]
    # `sample_n` is whatever the caller's lift was measured over: GAMES for the
    # MLB fair-line section, and since 2026-09-28 PAIRS AVERAGED for the
    # provider sections, which now pool instead of using a pair's own lift. The
    # threshold was written for game counts, so a pooled lift over 8-19 pairs
    # reports LOW -- stricter than the evidence strictly warrants, and the right
    # direction to be wrong in for a number that decides what gets bet.
    conf = "LOW" if (weak or sample_n < 20) else "MED"
    _PLAYS.append(Play(
        ev=ev, section=section, n_legs=3, breakeven=1 / j3,
        legs=pair_app_legs + [app], players=pair_players + [comp_player],
        confidence=conf, flash_player=flash_pl))
    return ev, j3, app


# ---------- Section 3 ----------

def _partner_desc(l) -> str:
    """Full partner-leg description INCLUDING stat and line, plus a flag for
    any leg whose probability is an estimate rather than a market devig. The
    stat was being dropped on 3-leg promo lineups, which made a soccer 'Shots'
    leg indistinguishable from a baseball stat in the output."""
    if getattr(l, "source", "book") == "model":
        flag = " [MODEL est]"
    else:
        flag = " [1-sided est]" if getattr(l, "one_sided", False) else ""
    return (f"{l.side.upper()} {l.player} ({l.team}) {l.stat} {l.line} "
            f"p={l.prob:.2f}{flag}")


def section_promos(date: str) -> str:
    flashes = _usable_flashes()
    lines = ["--- PROMO / FLASH-SALE LINEUPS ---"]
    for why in _FLASH_REJECTS:
        lines.append(f"  flash on the board but NOT usable -- {why}")
    if not flashes:
        if not _FLASH_REJECTS:
            lines.append("  no flash-sale/promo lines on the board right now")
        return "\n".join(lines)

    api = MLBStats()
    book_legs = _third_leg_pool(date)

    # Rank promo lineups on partners that can still be PLACED. Partners used to
    # come straight from the pool, so a flash whose best partner's game had
    # already started produced a top candidate that _apply_locks then deleted.
    # Because only cands[0] is registered as a Play, that removed the WHOLE
    # flash from TOP PLAYS -- and so from the phone push -- even when a live
    # partner was available. On 2026-08-25 that buried Paul Skenes (flash 6 ->
    # 3.5 K, model p=0.89) behind a Bobby Witt leg whose game began at 6:07 PM,
    # while a guessed-0.75 flash ranked first. Filtering here also stops the
    # printed lineups from advertising legs that can no longer be tapped.
    smap = _start_map()
    if smap:  # empty map = board has no start times; don't filter on nothing
        now = datetime.datetime.now(datetime.timezone.utc)
        book_legs = [l for l in book_legs if _leg_placeable(l.player, smap, now)]

    # Partners already spent on an earlier flash's lineup. Every flash used to
    # be built from the same pool independently, so they all picked the SAME
    # best one or two partners -- and _dedupe_plays, which forbids two entries
    # sharing a player, then kept only the highest-EV flash and silently
    # dropped the rest. On 2026-09-01 that lost the Coco Gauff promo (Total
    # Games 17.5 -> 14.5, +55.9% EV) and the Gerrit Cole one: both were built
    # on the same two partners as the Luzardo flash. Discounts are single-use
    # and rare, so each one deserves a lineup it can actually be placed in.
    used_partners: set[str] = set()
    for fl in flashes:
        name = fl["player_display_name"]
        league = fl.get("league")
        team = (fl.get("player_team") or "").upper()
        flash_line = fl.get("flash_sale_line_score") or fl.get("line_score")
        # Probability the flash leg hits, best source first:
        #   1. the distribution model -- MLB only, the one league with a stat
        #      series behind it;
        #   2. the MEASURED rate flashes have actually been beaten at, now that
        #      board.flash_line records the discounted line;
        #   3. FLASH_DEFAULT_PROB, a constant.
        #
        # Step 2 exists because step 3 was silently doing the work for every
        # non-MLB flash: the Alcaraz tennis flash on 2026-09-08 was published at
        # "+42% EV", a figure computed entirely from 0.75. The pooled rate will
        # be thin for a long while -- flashes are rare and single-use -- so it
        # only displaces the constant once there are MIN_FLASHES of them, and
        # says which it used either way.
        p_flash = None
        if league == "MLB":
            series = api.stat_series(name, fl.get("stat_type") or "")
            if series:
                from batch_pickem.distribution import line_probability
                lp = line_probability(series, float(flash_line))
                if lp:
                    p_flash = lp.prob_over
        src = "model"
        if p_flash is None:
            # NO LOCAL `from shared import boardedge` HERE. boardedge is
            # imported at module scope; re-importing it inside this branch
            # rebound the name as a FUNCTION LOCAL for the whole of
            # section_promos, so the later boardedge.tier_prob call below blew
            # up with UnboundLocalError on every run where this branch did not
            # execute -- i.e. whenever the MLB model produced a flash
            # probability and we never fell through to the measured path.
            # Latent for as long as the branch happened to run; killed the
            # 2026-09-15 run outright, AFTER the board was scraped and priced,
            # while building the report.
            measured = boardedge.flash_hit_rate()
            if measured and not measured["thin"]:
                p_flash = measured["rate"]
                src = f"measured {measured['n']} flashes"
            else:
                p_flash = FLASH_DEFAULT_PROB
                have = measured["n"] if measured else 0
                src = (f"default {FLASH_DEFAULT_PROB} -- only {have} graded "
                       f"flash(es) on record, need {boardedge.MIN_FLASHES}")

        lines.append(f"\n  FLASH: {name} ({league}) {fl.get('stat_type')} "
                     f"{fl.get('line_score')} -> {flash_line}  "
                     f"P(hit)={p_flash:.2f} [{src}]")

        # app-ready flash leg (discounts lower the line -> a MORE pick)
        flash_app = _app_leg("over", name, fl.get("stat_type"), flash_line, note="FLASH")
        goblin_app = "any GOBLIN pick (green icon / easier line)"

        def partner_app(l):
            return _app_leg(l.side, l.player, l.stat, l.line, l.team,
                            note=_third_leg_note(l))

        # candidate partners: best available legs from another game, minus the
        # ones an earlier flash already claimed (see used_partners)
        partners = [l for l in book_legs
                    if _eligible_third(l, team, [name])
                    and l.player not in used_partners][:3]
        # MEASURED where the archive supports it, inferred where it does not.
        #
        # IMPLIED_GOBLIN_PROB_* are derived by assuming PrizePicks holds its
        # house edge constant across entry types -- a reasonable guess when
        # nothing could check it. The archive now can: 5,365 goblin legs over
        # 67 games land at 0.659, not 0.750/0.714. Pricing with the guess
        # overstates a flash+goblin 2-pick by 9.1 EV points and the 3-pick by
        # 4.8, because a smaller true probability is being multiplied by the
        # same payout.
        _gob = boardedge.tier_prob("goblin", fallback=IMPLIED_GOBLIN_PROB_2PICK)
        goblin_p2 = _gob["p"]
        goblin_p3 = (_gob["p"] if _gob["source"] == "measured"
                     else IMPLIED_GOBLIN_PROB_3PICK)
        # One label, so a slip can never read as measured when it was guessed.
        _gob_note = ("measured" if _gob["source"] == "measured" else "implied")
        cands = []  # (ev, j, mult, display_legs, app_legs, players)
        if partners:
            p1 = partners[0]
            j = p_flash * p1.prob
            cands.append((j * entry_multiplier(2, 0) - 1, j, entry_multiplier(2, 0),
                          [f"flash {name}", _partner_desc(p1)],
                          [flash_app, partner_app(p1)], [name, p1.player]))
            if len(partners) >= 2:
                p2 = partners[1]
                j3 = p_flash * p1.prob * p2.prob
                cands.append((j3 * entry_multiplier(3, 0) - 1, j3, entry_multiplier(3, 0),
                              [f"flash {name}", _partner_desc(p1), _partner_desc(p2)],
                              [flash_app, partner_app(p1), partner_app(p2)],
                              [name, p1.player, p2.player]))
        # flash + goblin (2x), flash + goblin + best std (3.5x)
        j = p_flash * goblin_p2
        cands.append((j * entry_multiplier(2, 1) - 1, j, entry_multiplier(2, 1),
                      [f"flash {name}", f"any goblin ({_gob_note} p={goblin_p2:.3f})"],
                      [flash_app, goblin_app], [name]))
        if partners:
            p1 = partners[0]
            j = p_flash * goblin_p3 * p1.prob
            cands.append((j * entry_multiplier(3, 1) - 1, j, entry_multiplier(3, 1),
                          [f"flash {name}", f"any goblin ({_gob_note} p={goblin_p3:.3f})",
                           _partner_desc(p1)],
                          [flash_app, goblin_app, partner_app(p1)], [name, p1.player]))

        cands.sort(reverse=True, key=lambda c: c[0])
        for ev, j, mult, leg_desc, _app, _pls in cands:
            flag = " <-- BEST" if (ev == cands[0][0] and ev > 0) else ""
            lines.append(f"    EV {ev:+.1%}  P(all)={j:.3f} x {mult}x{flag}")
            for d in leg_desc:
                lines.append(f"       - {d}")
        # structured play: the single best promo lineup (+EV or not)
        if cands:
            ev, j, mult, leg_desc, app_legs, players = cands[0]
            # promo confidence: the flash leg's prob is a default guess for
            # non-MLB (0.75), and partners may be one-sided -> LOW unless an
            # MLB-modelled flash with two-sided partners
            guessed = (src != "model")
            weak_partner = any(_third_is_weak(pp) for pp in partners[:2])
            conf = _confidence(guessed_prob=guessed, has_one_sided=weak_partner)
            _PLAYS.append(Play(
                ev=ev, section="promo", n_legs=len(app_legs), breakeven=1 / j,
                legs=app_legs, players=players, confidence=conf,
                flash_player=name,  # promo entries are built on this flash leg
                note=f"needs app payout >= {1/j:.2f}x"))
            used_partners.update(pl for pl in players if pl != name)
    # The footnote has to match what was actually used, or it becomes the
    # thing a reader trusts instead of the number.
    if _gob["source"] == "measured":
        lines.append(
            f"\n  NOTE: goblin probability {_gob['p']:.3f} is MEASURED from "
            f"{_gob['legs']:,} graded legs over {_gob['games']} games, not "
            f"payout-ratio-implied. The implied figures "
            f"({IMPLIED_GOBLIN_PROB_2PICK}/{IMPLIED_GOBLIN_PROB_3PICK}) "
            f"assume PrizePicks holds its house edge constant and run about "
            f"{(IMPLIED_GOBLIN_PROB_2PICK - _gob['p']) * 100:.0f} points high. "
            f"Verify the app's displayed multiplier matches 2x / 3.5x before "
            f"betting.")
    else:
        lines.append(
            "\n  NOTE: goblin probabilities are payout-ratio-implied "
            f"({IMPLIED_GOBLIN_PROB_2PICK}/{IMPLIED_GOBLIN_PROB_3PICK}) "
            f"because the archive is thin -- {_gob['why']}. "
            "Verify the app's displayed multiplier matches 2x / 3.5x before "
            "betting.")
    return "\n".join(lines)


# ---------- Orchestration ----------

# Policy: the Odds API is spent at most ONCE per calendar day (first non-free
# run); every later run that day reuses the morning's matched data
# automatically. Floor 0 = spend until the key runs out (user's explicit
# choice), which is what makes the once-a-day rule the thing doing the
# rationing rather than the floor.
#
# MATCH_QUOTA_COST_EST = 150 used to sit here as "a full all-league match costs
# roughly this much quota". Nothing read it: the quota check compares the live
# `remaining` against DEFAULT_QUOTA_FLOOR and never against an estimate. A
# number that reads as a measured cost while reaching nothing is the pattern
# payouts.py labels rather than leaves lying around, and this one is not even a
# record worth keeping -- the legacy Odds API path it described is superseded
# by ParlayAPI.
DEFAULT_QUOTA_FLOOR = 0


def _board_step(board_source: str) -> tuple[str, str]:
    """(module to run, banner) for the board step of main().

    "parlayapi" reads PrizePicks' board off ParlayAPI and sends nothing to
    PrizePicks; anything else is the headed-Chrome scrape.
    """
    if board_source == "parlayapi":
        return ("batch_pickem.parlay_board",
                "[1/3] Fetching board from ParlayAPI (board_source=parlayapi; "
                "PrizePicks is not contacted)...")
    return ("batch_pickem.scrape",
            "[1/3] Scraping full board (Chrome window will open)...")


def report_books(more_books: bool = False) -> list[str]:
    """The books the 17:00 match prices against: DAILY_BOOKS, plus
    EXTRA_DAILY_BOOKS under --more-books."""
    from batch_pickem.match import DAILY_BOOKS, EXTRA_DAILY_BOOKS

    return DAILY_BOOKS + (EXTRA_DAILY_BOOKS if more_books else [])


def main(rec=None) -> None:
    # `rec` is the runlog row opened at the entry point below, or None
    # when main() is called directly from a test or the REPL. Nothing
    # here may depend on it existing.
    no_scrape = "--no-scrape" in sys.argv
    free_run = "--free" in sys.argv
    # Parsed once here so the override is visible next to the other flags,
    # rather than being re-derived from sys.argv deep inside the match branch.
    force_match = "--force-match" in sys.argv
    # --more-books: price against match.EXTRA_DAILY_BOOKS as well as
    # DAILY_BOOKS (~120 more credits a run). Opt-in here because it changes
    # the report's plays; run_daily.cmd -- the scheduled 17:00 run -- passes
    # it since 2026-10-20.
    more_books = "--more-books" in sys.argv
    quota_floor = DEFAULT_QUOTA_FLOOR
    if "--min-quota" in sys.argv:
        quota_floor = int(sys.argv[sys.argv.index("--min-quota") + 1])
    # --exclude "Name", repeatable: players already used in a placed entry.
    for i, a in enumerate(sys.argv):
        if a == "--exclude" and i + 1 < len(sys.argv):
            EXCLUDED_PLAYERS.add(_excl_key(sys.argv[i + 1]))
    if EXCLUDED_PLAYERS:
        print(f"excluding {len(EXCLUDED_PLAYERS)} player(s) already used: "
              + ", ".join(f"{i.upper()}. {s.title()}"
                          for s, i in sorted(EXCLUDED_PLAYERS)))
    today = datetime.date.today().isoformat()
    REPORTS.mkdir(parents=True, exist_ok=True)

    board_source = get_board_source()
    if rec:
        rec.update(board_parlayapi=int(board_source == "parlayapi"))
    if not no_scrape:
        # board_source "parlayapi": DataDome has blocked this network, so the
        # board comes from ParlayAPI's prizepicks book and NO request goes to
        # PrizePicks -- every retry against a block is another flagged visit.
        # Same exit-code contract as the scrape, so the failure handling below
        # applies to both. See batch_pickem/parlay_board.py for what that
        # board lacks (wager_sides, flash lines, real projection ids).
        module, banner = _board_step(board_source)
        print(banner)
        r = subprocess.run([sys.executable, "-u", "-m", module], cwd=str(ROOT))
        if r.returncode != 0:
            print("scrape failed; continuing with existing board", file=sys.stderr)
            # IT REACHES THE RUN LOG NOW, AND SIX SILENT FAILURES ARE WHY.
            #
            # 2026-10-12 17:00 through 2026-10-13 20:45: the DataDome check
            # timed out on all six scans and every one of them recorded `ok`,
            # because the failure was printed to stderr and the run carried on.
            # The report said "BOARD IS STALE -- nothing in this report is
            # placeable" each time, so the push was honest; the RUN LOG was
            # not, and `check_job_failures` -- the check built for exactly "a
            # job is failing" -- had nothing to count.
            #
            # What eventually noticed was watchdog's `board_stale` at 18:30 on
            # the 13th, 25 hours after the first failure, because that check
            # waits for the board to cross BOARD_MAX_H (26h). Correct, and a
            # whole slate late.
            #
            # A METRIC WHEN THE BOARD IS STILL GOOD, A FAILURE WHEN IT IS NOT,
            # which is the distinction the convention a few lines below draws
            # for `match_failed`: upstream flakiness must not summon an
            # unattended SRE run nightly. A scrape that fails over a FRESH
            # board costs nothing -- today's lines are already on disk. One
            # that fails over a stale board means nothing downstream is
            # placeable, and that is the job not doing its job.
            if rec:
                rec.update(scrape_failed=1)
            if not _board_fresh():
                age = _board_age_hours()
                why = (f"scrape failed and the board is "
                       f"{'missing' if age is None else f'{age:.1f}h old'}: "
                       f"nothing in this run is placeable")
                print(why, file=sys.stderr)
                if rec:
                    rec.fail(why)

        # ParlayAPI bills 3 credits per (book, league) regardless of slate
        # size, so a full match costs ~48 credits against 1000/month -- there
        # is nothing to ration. The once-a-day policy below exists only for the
        # legacy Odds API path (--odds-api), where one slate cost ~195 of 500.
        if "--odds-api" not in sys.argv:
            from batch_pickem.match import run_all_parlay
            # --free still means "spend nothing". ParlayAPI credits are cheap
            # but not free: ~12 per league per run, and the scheduled task
            # fires twice a day, which overruns the 1000/month tier. The
            # intended shape is one full match in the morning and a --free
            # reuse at 5PM -- _matched_fresh() accepts same-day data, so
            # Section 1 still runs.
            age = (f"{(time.time() - MATCHED.stat().st_mtime) / 3600:.1f}h old"
                   if MATCHED.exists() else "MISSING")
            # Once per calendar day by default, to ration credits. That policy
            # is about frugality, not correctness: reusing a morning match for
            # an evening slate prices tonight's games off hours-old book lines.
            #
            # --force-match OVERRIDES EVERYTHING, including --free. It used to
            # sit behind free_run in the same condition, so --free silently won
            # and the run reused stale data while believing it had been told to
            # refresh. run_daily.cmd hardcodes --force-match precisely so the
            # scheduled run is always fresh, and that guarantee has to survive
            # someone later adding --free to the task action.
            if not force_match and (free_run or _matched_fresh()):
                why = "free run" if free_run else "already matched today"
                print(f"[2/3] No ParlayAPI usage ({why}). "
                      f"Reusing previous match ({age}).")
                _QUOTA_NOTE["text"] = f"ParlayAPI: NOT used ({why}; data {age})"
            else:
                print("[2/3] Matching all leagues via ParlayAPI...")
                try:
                    books = report_books(more_books)
                    client_credits = run_all_parlay(books)
                    _QUOTA_NOTE["text"] = (
                        f"Source: ParlayAPI, {len(books)} books "
                        "(3 credits/book/league); "
                        f"{len(client_credits)} props matched")
                    if rec:
                        rec.update(matched_props=len(client_credits),
                                   match_books=len(books))
                except RuntimeError as e:
                    print(f"match failed: {e}", file=sys.stderr)
                    _QUOTA_NOTE["text"] = f"ParlayAPI: match FAILED ({e})"
                    # A METRIC, NOT rec.fail(). This branch is where an
                    # upstream fault lands -- ParlayAPI answered /events with
                    # HTTP 500 at 18:30 on 2026-10-02 and the whole match was
                    # abandoned -- and the run still exits 0 and reports off
                    # the previous match file. Recording it failed would feed
                    # run/watchdog.py's job_failing, which DISPATCHES the SRE
                    # agent; a bad evening upstream would then summon an agent
                    # every night to fix something no code change can reach.
                    # That is the trap SRE_DISPATCH_ISSUES is filtered by. The
                    # fact still has to be WRITTEN DOWN somewhere, which until
                    # now it was not, so it is a metric on a run that is
                    # honestly `ok` -- the report was built, off stale prices.
                    if rec:
                        rec.update(match_failed=str(e)[:200])
            return _build_report()

        from shared.feeds.oddsapi import OddsClient
        matched = ROOT / "data" / "matched_latest.jsonl"
        matched_today = (matched.exists()
                         and datetime.date.fromtimestamp(matched.stat().st_mtime)
                         == datetime.date.today())
        def _age() -> str:
            if not matched.exists():
                return "MISSING"
            return f"{(time.time() - matched.stat().st_mtime) / 3600:.1f}h old"

        # Same precedence as the ParlayAPI branch above: --force-match beats
        # --free. Keeping the two paths consistent matters because the only
        # way to notice they had diverged would be a stale report that looked
        # fine.
        if free_run and not force_match:
            print(f"[2/3] FREE RUN: no Odds API usage. "
                  f"Section 1 uses previous matched data ({_age()}).")
            _QUOTA_NOTE["text"] = f"Odds API: NOT used (free run; match data {_age()})"
        elif matched_today and not force_match:
            print(f"[2/3] Already matched today ({_age()}); once-a-day policy "
                  "-> no Odds API usage. Override with --force-match.")
            _QUOTA_NOTE["text"] = (f"Odds API: NOT used (already spent today; "
                                   f"match data {_age()})")
        else:
            remaining = None
            try:
                remaining = OddsClient().quota_remaining()
            except RuntimeError as e:
                print(f"quota check failed ({e}); attempting match anyway",
                      file=sys.stderr)
            if remaining is not None and remaining < quota_floor:
                print(f"[2/3] SKIPPING match: quota {remaining} < floor {quota_floor}.")
                _QUOTA_NOTE["text"] = (f"Odds API: NOT used (quota {remaining} below "
                                       f"floor; match data {_age()})")
            else:
                print(f"[2/3] Matching all leagues (quota before: {remaining})...")
                from batch_pickem.match import run_all
                try:
                    run_all(cheap=True)  # dormant leagues skip free
                    after = OddsClient().quota_remaining()
                    used = (remaining - after) if (remaining is not None
                                                   and after is not None) else None
                    _QUOTA_NOTE["text"] = (
                        f"Odds API: USED ~{used if used is not None else '?'} credits "
                        f"this run; {after} remaining this month")
                except RuntimeError as e:
                    print(f"match failed: {e}", file=sys.stderr)
                    _QUOTA_NOTE["text"] = f"Odds API: match FAILED ({e}); data {_age()}"

    _build_report()


_SECTION_ERRORS: list[tuple[str, str]] = []


def _section(name: str, fn, *args) -> str:
    """One report section, isolated: a section that raises is named in the
    report and the run log instead of killing the report.

    2026-10-20 17:00: a single reset connection to statsapi.mlb.com inside
    section 2's lineup fetch raised out of _build_report, so the match (already
    paid for) produced no report and no push, and section 1's book-priced
    plays -- which need no lineups at all -- were lost with it. Every section
    reaches a different upstream (MLB stats, lineups, the promo board, the
    line-shift model), so one bad dependency must cost one section.
    """
    try:
        return fn(*args)
    except Exception as e:                          # noqa: BLE001
        err = f"{type(e).__name__}: {str(e)[:200]}"
        print(f"!! section {name} failed: {err}", file=sys.stderr)
        _SECTION_ERRORS.append((name, err))
        return f"  (section failed: {err})"


def _build_report() -> None:
    """Sections -> report file -> phone push. Split out of main() so both the
    ParlayAPI and legacy Odds API paths end the same way."""
    today = datetime.date.today().isoformat()
    print("[3/3] Building report...\n")
    # Run sections (they populate _PLAYS as a side effect).
    _PLAYS.clear()
    _POOL_CACHE.clear()
    _MODEL_NOTE["text"] = ""
    _SECTION_ERRORS.clear()
    s1 = _section("1. edges", section_edges)
    s2a = _section("2. fair-line correlation", section_fair_line_correlation, today)
    s2b = _section("2. provider correlation", section_provider_correlation, today)
    s3 = _section("3. promos", section_promos, today)
    s4 = _section("4. line-shift watchlist", section_line_shift_watchlist)

    _apply_locks(tonight_only="--tonight" in sys.argv)  # drop locked (and,
    # with --tonight, tomorrow's) plays; annotate minutes-to-lock
    _apply_paper_suppression()
    top_block, concentration = _top_plays_block()
    parts = [
        f"# Daily edge report -- {today} {time.strftime('%H:%M')}",
        # Ahead of everything, including the quota line: if the board is stale
        # nothing else in the report means what it appears to mean.
        *([_board_stale_banner()] if not _board_fresh() else []),
        _QUOTA_NOTE["text"],
        *([_MODEL_NOTE["text"]] if _MODEL_NOTE["text"] else []),
        *(f"!! SECTION {name} FAILED ({err}) -- its plays are missing from "
          f"this report" for name, err in _SECTION_ERRORS),
        top_block,
        "\n== 1. EDGES + CORRELATION RUNDOWN ==", s1,
        "\n== 2. FAIR-LINE CORRELATION PICKS ==", s2a, s2b,
        "\n== 3. PROMOS ==", s3,
        "\n== 4. LINE-SHIFT WATCHLIST (graded, not played) ==", s4,
    ]
    report = "\n".join(parts)
    out = REPORTS / f"daily_{today}.txt"
    out.write_text(report, encoding="utf-8")
    # Push BEFORE printing. The phone summary is the only part of this run the
    # user actually sees, and printing is the fragile step: stdout is a
    # redirected log file under run_daily.cmd, so one un-encodable player name
    # kills the process (2026-08-25, "Laura Juskaite"). Printing must never be
    # able to swallow the notification.
    _notify_phone(today, concentration)
    # UTF-8 OR NOTHING. Windows hands this a cp1252 stdout, so a single
    # non-Latin-1 character in a player name raises UnicodeEncodeError and the
    # run exits non-zero having actually succeeded. Seen twice now: "Laura
    # Juskaite" on 2026-08-25 and a name carrying U+0117 on 2026-09-20, both
    # of which wrote the report and sent the push before dying on the console.
    #
    # errors="replace" rather than a re-encode: a mangled character in a
    # terminal dump is a cosmetic loss, and the file at `out` is written in
    # real UTF-8 regardless.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    print(report)
    print(f"\nSaved -> {out}")


def _dedupe_plays(plays: list[Play]) -> list[Play]:
    """Rank by RISK-ADJUSTED EV (so a solid play can outrank a shaky bigger
    one) and return a set of entries that share NO players at all.

    Hard constraint: once a player is used by a higher-ranked entry, every
    lower-ranked entry containing him is dropped. Overlapping entries are not
    independent bets -- when the shared leg misses they all lose together, so
    stacking them multiplies exposure while looking like diversification.

    Each flash/discount leg is likewise used AT MOST ONCE (discounts are
    single-use, so several entries needing the same flash is invalid).
    """
    used_players: set[str] = set()
    used_flash: set[str] = set()
    out = []
    for p in sorted(plays, key=_risk_score, reverse=True):
        names = {name_key(pl) for pl in p.players}
        if names & used_players:
            continue  # shares a player with an already-selected entry
        if p.flash_player and p.flash_player in used_flash:
            continue  # this flash is already committed to a higher-value entry
        used_players |= names
        if p.flash_player:
            used_flash.add(p.flash_player)
        out.append(p)
    return out


# Always surface this many entries, even when none clear breakeven, so the
# report and the phone push are never a bare "pass" with nothing to look at.
MIN_TOP_PLAYS = 3


# Players already used today. A PrizePicks player can appear in only one entry,
# so once a leg is placed every recommendation containing it is dead -- and the
# report kept offering them, which meant re-reading the whole list to find
# something placeable. Set with --exclude "Name" (repeatable).
EXCLUDED_PLAYERS: set[str] = set()


def _excl_key(name: str) -> tuple[str, str]:
    """(surname, first initial) -- how an exclusion is matched.

    Exact matching is too brittle for a name typed from memory: "Jaden Maiava"
    did not exclude the board's "JAYDEN Maiava", and the play was recommended
    anyway. Surname plus first initial absorbs spelling drift, and over-matching
    is the safe direction -- dropping one extra play costs nothing, while being
    offered an unplaceable entry costs a re-read of the whole list.
    """
    parts = [w for w in name_key(name).split() if w]
    if not parts:
        return ("", "")
    return (parts[-1], parts[0][:1])


def _is_excluded(p: Play) -> bool:
    if not EXCLUDED_PLAYERS:
        return False
    return any(_excl_key(x) in EXCLUDED_PLAYERS for x in (p.players or []))


def _selected_plays(n: int = 5) -> list[Play]:
    """The entries to show: highest risk-adjusted EV, sharing no players.

    Positive-EV entries come first. If fewer than MIN_TOP_PLAYS are +EV, the
    list is topped up with the best remaining (-EV) entries so there is always
    something concrete to look at -- they are labelled as below breakeven
    everywhere they are rendered.

    Entries containing an excluded player are dropped outright rather than
    ranked and shown greyed: a play you cannot place is not a play.
    """
    ranked = [p for p in _dedupe_plays(_PLAYS) if not _is_excluded(p)]
    plays = [p for p in ranked if p.ev > 0][:n]
    if len(plays) < MIN_TOP_PLAYS:
        plays += [p for p in ranked if p.ev <= 0][:MIN_TOP_PLAYS - len(plays)]
    return plays


def _no_plays_diagnosis() -> list[str]:
    """Why TOP PLAYS is empty, in the caller's own terms.

    'No entries' has two very different causes that used to print the same
    line: nothing was ever BUILT (no legal third leg exists on a --free day),
    or entries were built and then all DROPPED as unplaceable. The first is a
    quota/board problem you can act on; the second is usually one bad leg.
    """
    built = _DROPS.get("built", 0)
    reasons = _DROPS.get("reasons") or {}
    out = []
    # A stale board explains everything below it, so it goes first -- otherwise
    # the reader works through per-leg reasons for a slate that never applied.
    if not _board_fresh():
        out.append(f"THE SCRAPE DID NOT REFRESH THE BOARD -- it is "
                   f"{_board_age_str()}.")
        out.append("  Nothing could be placed from it regardless of edge. "
                   "Re-run the scrape.")
    if built and reasons:
        out.append(f"{built} entr{'y was' if built == 1 else 'ies were'} built, "
                   f"then dropped as unplaceable:")
        for why, cnt in sorted(reasons.items(), key=lambda kv: -kv[1]):
            out.append(f"  {cnt} x {why}")
    else:
        out.append("0 candidate entries were built.")
    # The structural cause, when it applies: with no fresh book-priced legs a
    # same-team pair has no legal third leg except a flash, so a day with no
    # usable flash can produce nothing at all no matter how strong the pairs.
    if not _matched_fresh():
        pool = _POOL_CACHE.get("legs") or []
        n_model = sum(1 for l in pool
                      if getattr(l, "source", "book") == "model")
        out.append("Section 1 is skipped (stale match data), so there are no "
                   f"book-priced third legs; the model supplied {n_model}.")
        if not n_model:
            out.append("  " + (_MODEL_NOTE["text"] or
                       "no model legs either -- no confirmed MLB lineups yet, "
                       "or none cleared the sample/stability filters"))
        for why in _FLASH_REJECTS:
            out.append(f"Flash on the board but unusable -- {why}")
        out.append("=> Re-run WITHOUT --free to restore book-priced legs.")
    return out


def _top_plays_block(n: int = 5) -> tuple[str, str]:
    """Formatted TOP PLAYS section + a concentration-warning string."""
    plays = _selected_plays(n)
    if not plays:
        # sub-lines arrive pre-indented; only top-level reasons get a bullet
        why = "\n".join(f"  {l}" if l.startswith(" ") else f"  - {l}"
                        for l in _no_plays_diagnosis())
        return ("\n== TOP PLAYS ==\n  No entries could be built today.\n"
                + why, "")

    # Entries are player-disjoint by construction (_dedupe_plays), so this is
    # an invariant check rather than an expected warning.
    from collections import Counter
    counts = Counter(name_key(pl) for p in plays for pl in set(p.players))
    shared = [(pl, c) for pl, c in counts.items() if c >= 2]
    concentration = ""
    if shared:
        pl, c = max(shared, key=lambda x: x[1])
        concentration = (f"CONCENTRATION: '{pl}' is in {c} of the top {len(plays)} "
                         "plays -- if you bet several, treat them as ONE position.")

    n_pos = sum(1 for p in plays if p.ev > 0)
    lines = ["\n== TOP PLAYS (ranked by trust-adjusted EV; verify app payout >= breakeven) ==",
             "   confidence: HIGH=multi-book two-sided | MED=measured corr / single-book"
             " | LOW=one-sided est or guessed prob",
             "   no player appears in more than one entry"]
    if n_pos == 0:
        lines.append("   !! NOTHING IS +EV TODAY -- all entries below are under "
                     "breakeven. Best available, not recommended bets.")
    lines.append("")
    for i, p in enumerate(plays, 1):
        tag = "" if p.ev > 0 else "  [UNDER BREAKEVEN -- not +EV]"
        lines.append(f"{i}. [{p.confidence}] {p.ev:+.0%} EV  {p.n_legs}-leg [{p.section}]  "
                     f"need >= {p.breakeven:.2f}x{_lock_tag(p)}{tag}")
        for leg in p.legs:
            lines.append(f"     - {leg}")
    if concentration:
        lines.append(f"\n  !! {concentration}")
    return "\n".join(lines), concentration


def _lock_tag(p: Play) -> str:
    if p.locks_in_min is None:
        return ""
    m = int(p.locks_in_min)
    if p.locks_in_min <= NEAR_LOCK_MIN:
        return f"   [!! LOCKS IN {m}m -- verify line is still live]"
    if p.locks_in_min < 180:
        return f"   [locks in {m}m]"
    return f"   [locks in {m // 60}h{m % 60:02d}m]"


def _notify_phone(today: str, concentration: str) -> None:
    """Push a readable top-plays summary to the phone via ntfy.sh, if set.

    Setup: install the ntfy app, subscribe to a private topic, put
    {"ntfy_topic": "<topic>"} in config.local.json. Free, no account.
    """
    from shared.config import _load_local

    topic = _load_local().get("ntfy_topic")
    if not topic:
        return
    # No argument: share _selected_plays' default cap with the report's
    # TOP PLAYS block. A smaller cap here would silently hide a qualifying
    # +EV entry from the phone, which is the surface actually acted on.
    plays = _selected_plays()
    n_pos = sum(1 for p in plays if p.ev > 0)
    if plays:
        blocks = []
        if n_pos == 0:
            blocks.append("!! NOTHING IS +EV TODAY -- best available only, "
                          "all under breakeven.")
        for i, p in enumerate(plays, 1):
            tag = "" if p.ev > 0 else "  [UNDER BREAKEVEN]"
            head = (f"#{i}  [{p.confidence}]  {p.ev:+.0%} EV  |  {p.n_legs}-leg  "
                    f"|  need {p.breakeven:.1f}x+{_lock_tag(p)}{tag}")
            leg_lines = "\n".join(f"  - {l}" for l in p.legs)
            blocks.append(head + "\n" + leg_lines)
        body = "\n\n".join(blocks)
    else:
        body = "No entries could be built today.\n" + "\n".join(
            l if l.startswith(" ") else f"- {l}" for l in _no_plays_diagnosis())
    if concentration:
        body += f"\n\n!! {concentration}"
    body += f"\n\n{_QUOTA_NOTE['text']}"

    if not _board_fresh():
        # Must not read as a quiet no-edge day: this one needs a re-scrape,
        # and the phone title is the only part most runs are judged by.
        title = f"PrizePicks {today}: SCRAPE FAILED, board {_board_age_str()}"
    elif not plays:
        title = f"PrizePicks {today}: no entries"
    elif n_pos == 0:
        title = f"PrizePicks {today}: no +EV ({len(plays)} shown)"
    else:
        title = (f"PrizePicks {today}: {n_pos} +EV play(s), "
                 f"best {plays[0].ev:+.0%}")
    try:
        from curl_cffi import requests as _rq
        _rq.post(f"https://ntfy.sh/{topic}", data=body.encode("utf-8"),
                 headers={"Title": title, "Priority": "default",
                          "Tags": "chart_with_upwards_trend"},
                 timeout=20)
        print(f"Pushed summary to ntfy topic '{topic}'")
    except Exception as e:
        print(f"ntfy push failed: {e}", file=sys.stderr)


def cli() -> None:
    """One runlog row around the 17:00 scan. THIS JOB HAD NO ROW IN `runs`.

    Every job in docs/PIPELINE.md's ordered list depends on this one, and it
    was the only one invisible to v_job_health -- no track() call anywhere in
    batch_pickem/. On 2026-10-02 it died at 17:05:46 (a socket read timeout
    escaping `except urllib.error.URLError`, fixed in ce3726d) and the run log
    had nothing to say about it either way.

    What DID eventually notice was run/watchdog.py's `check_task_ran`, at 18:30
    -- 75 minutes later, and from OUTSIDE: it reads the scheduled task's exit
    code, not this repo's own record of its own work. `check_job_failures`,
    which is the check actually built for "a job is failing", could not see it
    at all, because there was no `daily` row for a failure to be counted
    against. Nothing in between did better: push_compare at 17:20 recorded
    {"skipped": "no batch report"} with status ok, and snapshot_lines at 17:10
    read the PREVIOUS DAY's matched_latest.jsonl and recorded `ok` over a slate
    it never collected -- that one went unnoticed for 38 hours, until a
    closing-lines freshness check. ce3726d named this gap in its own commit
    message and deferred it; this is it.

    AN EXCEPTION is what marks the run failed -- `track` re-raises, so the
    scheduler and run_daily.cmd's `exit /b %RC%` see exactly what they saw
    before. A match abandoned because an upstream 500'd is NOT marked failed;
    see the `match_failed` metric in main() for why.

    Not added to run/watchdog.py's EXPECTED_JOBS, which is what would alert on
    this job being ABSENT rather than failing: check_board already judges that
    from board_latest.jsonl, and board_stale/board_missing is the same
    condition read closer to the source. Two owners for one condition is the
    flap FEED_ISSUES exists to avoid.

    A NAMED FUNCTION rather than the body of `if __name__ == "__main__"`, so
    the wiring is reachable from a test. An untested entry point is how this
    job went a month with no run log in the first place.
    """
    from shared import runlog

    with runlog.track("daily") as _rec:
        main(_rec)
        # MEASURED AT THE END, so it answers "did THIS run move the file".
        # ~0 on a healthy run and ~24 on 2026-10-02's, and it is the one
        # number that would have told that story at a glance: this file is
        # what run/snapshot_lines.py reads ten minutes later, and a run that
        # does not move it leaves that job re-reading yesterday's slate.
        # A METRIC, not a failure -- same convention as match_failed: the
        # report was built and pushed, minus a section an upstream broke.
        if _SECTION_ERRORS:
            _rec.update(sections_failed=len(_SECTION_ERRORS))
        if MATCHED.exists():
            _rec.update(matched_age_h=round(
                (time.time() - MATCHED.stat().st_mtime) / 3600, 2))


if __name__ == "__main__":
    cli()
