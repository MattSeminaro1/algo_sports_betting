"""Sportsbook price primitives, shared by every capability.

BookLine is one book's two-sided quote at one point. It lived in
batch_pickem/match.py, but nothing about it is PrizePicks-specific: it is just
"a book quoted Over/Under at this number", which is equally the input to a
prediction-market fair value. Keeping it here lets shared/feeds/ build quotes
without importing the pick'em matcher, which would invert the dependency.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.devig import devig_two_way


@dataclass
class BookLine:
    book: str
    player: str
    market: str
    point: float
    over_american: float | None
    under_american: float | None
    # Seconds since the book last updated this quote, when the feed says
    # (ParlayAPI's age_seconds). batch_pickem/line_shift.guard() refuses to
    # trust a shifted price built on an old quote: the gap may be news the
    # book has not caught up with yet.
    age_s: float | None = None

    def devigged_over(self, method: str = "multiplicative") -> float | None:
        """No-vig P(over), or None when the book quoted only one side.

        Returning None rather than guessing is deliberate: a one-sided quote
        cannot be devigged, only haircut-estimated, and callers that care about
        that difference need to see the absence.
        """
        if self.over_american is None or self.under_american is None:
            return None
        return devig_two_way(self.over_american, self.under_american, method).prob_over
