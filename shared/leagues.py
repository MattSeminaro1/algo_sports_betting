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
