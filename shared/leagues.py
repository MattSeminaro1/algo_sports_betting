"""PrizePicks board league names, and the period variants layered on them.

The board lists the same sport several times: NFL, NFL1H, NFL1Q, NFLSZN, and
MLB alongside MLBLIVE. The suffix is a DIFFERENT EVENT -- a first-half line
against a full-game market is not the same bet -- but it is the SAME SPORT to
anything that connects to a feed.

Both facts were needed in three places and the regex was written out in two of
them (`prediction/pickem_ui.py` and `run/coverage_audit.py`) before this module
existed, which is the shape of bug this repo keeps paying for: two copies of
one rule, drifting. It lives here so the third caller -- the stream collector,
which has to turn a board league into a sport key -- did not make a fourth.
"""

from __future__ import annotations

import re

# Period, season and in-play variants. Anchored: a league is a variant only
# when the marker ENDS the name, so "NFL1H" is one and a league merely
# containing a digit is not.
PERIOD_RE = re.compile(r"(\d(?:H|Q|P)|SZN|LIVE)$")


def base_league(league: str | None) -> str:
    """WNBA1H -> WNBA, NFLSZN -> NFL, MLBLIVE -> MLB.

    Which sport to STREAM and which leg to PRICE are different questions, and
    conflating them was why an all-period slip showed nothing at all: no leg
    mapped, so no stream ever started, so the page sat empty even though the
    feed was one call away.

    Streaming is free, so it is generous -- warm the base sport for anything on
    the slip. Pricing stays strict and still refuses period props, because a
    first-half line against a full-game market is a different event.
    """
    lg = (league or "").upper()
    return PERIOD_RE.sub("", lg) or lg


def is_period_league(league: str | None) -> bool:
    """Is this a period/season/in-play variant rather than the full game?"""
    return bool(PERIOD_RE.search((league or "").upper()))


# SZN is the one variant that is NOT a game. NFL1H, WNBA1Q and MLBLIVE are
# markets on a single scheduled fixture; NFLSZN is a season total, which
# belongs to no fixture at all. Linking one to a game would attach a
# season-long number to whichever game happened to start at the right time.
SEASON_RE = re.compile(r"SZN$")


def is_season_league(league: str | None) -> bool:
    """NFLSZN, NBASZN, NHLSZN -- a season total, not a game."""
    return bool(SEASON_RE.search((league or "").upper()))


# The market phrases PrizePicks appends to an opponent, anchored to the END.
#
# Counted on one live board: "1st Inning" 833, "1st Half" 425, "MAPS 1-2" 406,
# "Season" 264, "1+2+3 Innings" 208, "1+2+3+4+5 Innings" 202, "1st Set" 172,
# "1Q" 105, "MAP 1" 84, "MAP 3" 35, "1+2 Innings" 14.
#
# STRIPPED FROM THE END, NOT TAKEN FROM THE FRONT. Taking the leading token
# works for "ATL 1st Half" and destroys "Team Liquid MAPS 1-2" -> "Team", and
# esports and tennis are exactly where the multi-word names live. Anchoring
# the market phrase instead leaves any name untouched that does not end in
# one: "ATL" and "Team Liquid" both pass through unchanged.
_MARKET_SUFFIX_RE = re.compile(
    r"\s+(?:MAPS?\s+\d+(?:-\d+)?"          # MAP 1, MAPS 1-2
    r"|\d+(?:st|nd|rd|th)\s+\w+"           # 1st Half, 1st Inning, 1st Set
    r"|\dQ|\dH|\dP"                        # 1Q, 2H, 1P
    r"|Season"                             # season-long
    r"|[\d+]+\s+Innings?)\s*$",            # 1+2+3 Innings
    re.IGNORECASE)


def base_opponent(description: str | None) -> str:
    """"ATL 1st Half" -> "ATL"; "Team Liquid MAPS 1-2" -> "Team Liquid".

    A PrizePicks board row names the opponent in `description`, and on a
    period or map-based board that string carries the MARKET too. Matching the
    whole string finds no team, so the row links to nothing: all 328 NFL1H
    rows and every CS2, VAL and R6 row on the live board failed here.

    Safe to apply to any league -- only a recognised trailing market phrase is
    removed, so an ordinary opponent is returned unchanged.
    """
    return _MARKET_SUFFIX_RE.sub("", (description or "").strip()).strip()
