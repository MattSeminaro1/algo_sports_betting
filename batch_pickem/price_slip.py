"""Price a PrizePicks slip against sportsbook consensus, before you place it.

    python -m batch_pickem.price_slip \
        "under CJ Abrams / Hitter Fantasy Score / 7" \
        "over Randy Dobnak / Pitcher Strikeouts / 2.5"

Each leg is "side player / stat / line". The entry multiplier is looked up from
the measured payout table, or given with --mult when the app displays something
else (promos, correlated entries).

WHAT THIS DOES THAT THE DAILY REPORT DOES NOT
---------------------------------------------
The daily report ranks a board. This prices the specific entry you are about to
submit, including the three things that decide whether it is actually +EV:

  * the exact side correspondence on whole-number lines (pushes.exact_side_prob)
  * the push demotion, priced against the real payout ladder
  * staleness -- a book price from before first pitch is not evidence about a
    game already in progress, and this says so rather than quietly using it

IT WILL USUALLY SAY PASS. On the measured board no standard leg clears the
55.03% per-leg bar on its own, so an entry of standard legs is normally -EV.
That is the finding, not a failure of the tool.
"""

from __future__ import annotations

import argparse
import datetime
import json
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

from batch_pickem.payouts import POWER_MULT, void_ladder
from batch_pickem.pushes import (LegProbs, entry_ev, exact_side_prob,
                                 from_book_probability, integer_valued,
                                 is_pushable)
from shared.names import name_key

ROOT = Path(__file__).resolve().parent.parent
MATCHED = ROOT / "data" / "matched_latest.jsonl"
BOARD = ROOT / "data" / "board_latest.jsonl"

# A book quote taken before a game started says nothing about a game already
# under way. Beyond this the leg is reported as unpriced rather than priced
# wrongly -- the mistake that produced most of this project's false signals.
MAX_QUOTE_AGE_MIN = 240

# How far a book's line may sit from the PrizePicks line and still be usable.
# Only 0.5 is ever admissible, and only on a whole PP line over an integer
# stat, where exact_side_prob turns the offset into an exact price for one
# side. Anything further is a different event.
BOOK_LINE_TOLERANCE = 0.5


@dataclass
class PricedLeg:
    side: str
    player: str
    stat: str
    line: float
    prob: float | None = None
    push: float = 0.0
    n_books: int = 0
    dispersion: float | None = None
    book_line: float | None = None
    push_from_books: bool = False   # push derived from two straddling rungs,
                                    # which is exact -- not an assumed rate
    # True while `prob` is still the book's CONDITIONAL number (P(win | no
    # push)), which is what a devig at a pushable line gives. Normalised to
    # unconditional once the push rate is known -- see attach_push_rates.
    _conditional: bool = False
    # When no book sits at the exact line, neighbouring rungs still CONSTRAIN
    # the answer: P(over L) falls as L rises. These carry that interval so a
    # leg can say "42-61%" instead of nothing. A bound is not a point estimate
    # and never becomes `prob`.
    prob_low: float | None = None
    prob_high: float | None = None
    note: str = ""

    @property
    def priced(self) -> bool:
        return self.prob is not None

    @property
    def conditional(self) -> float | None:
        """P(win | a decision is reached) -- the number to compare to the bar."""
        if self.prob is None:
            return None
        live = 1.0 - self.push
        return self.prob / live if live > 1e-9 else None

    def as_probs(self) -> LegProbs:
        """Three-way outcome. `prob` is unconditional by this point."""
        return LegProbs(self.prob, self.push,
                        max(0.0, 1.0 - self.prob - self.push))


_matched_cache: tuple[float, int, list[dict]] | None = None


def _load_matched() -> list[dict]:
    """Parsed matched_latest.jsonl, cached on the file's mtime and size.

    The file is ~1.7MB and roughly 1900 rows. Callers ask for it per leg and
    per side -- and the live UI asked once a second -- so re-parsing it every
    time was the single biggest cost in the loop. Keyed on (mtime, size) so a
    fresh match is picked up automatically without a restart.
    """
    global _matched_cache
    if not MATCHED.exists():
        return []
    st = MATCHED.stat()
    key = (st.st_mtime, st.st_size)
    if _matched_cache and _matched_cache[:2] == key:
        return _matched_cache[2]
    rows = [json.loads(l) for l in
            MATCHED.read_text(encoding="utf-8").splitlines() if l.strip()]
    _matched_cache = (key[0], key[1], rows)
    return rows


def _quote_age_minutes() -> float | None:
    if not MATCHED.exists():
        return None
    mtime = datetime.datetime.fromtimestamp(MATCHED.stat().st_mtime)
    return (datetime.datetime.now() - mtime).total_seconds() / 60.0


def price_leg(leg: PricedLeg, matched: list[dict]) -> PricedLeg:
    """Attach a book probability to one leg, or explain why it has none."""
    key = (name_key(leg.player), leg.stat.strip().lower())
    cands = [m for m in matched
             if (name_key(m.get("player") or ""),
                 (m.get("pp_stat") or "").lower()) == key
             and m.get("fair_prob_over") is not None
             and m.get("book_line") is not None]
    if not cands:
        leg.note = "no book prices this player/stat"
        return leg

    # Book lines available for this player/stat, deduped.
    rungs = {}
    for m in cands:
        rungs.setdefault(float(m["book_line"]), m)

    # PUSH, DERIVED. On a whole PP line L, a book quoting BOTH L-0.5 and L+0.5
    # pins the push exactly: P(X == L) = P(X > L-0.5) - P(X > L+0.5). That beats
    # any assumed rate, so it is taken whenever both rungs exist.
    if float(leg.line).is_integer() and integer_valued(leg.stat):
        lo, hi = leg.line - 0.5, leg.line + 0.5
        if lo in rungs and hi in rungs:
            gap = (float(rungs[lo]["fair_prob_over"])
                   - float(rungs[hi]["fair_prob_over"]))
            if 0.0 <= gap < 0.9:
                leg.push = round(gap, 4)
                leg.push_from_books = True

    # Pick the rung that can price THIS SIDE, not merely the nearest one.
    # On a whole PP line the two sides are priced by DIFFERENT rungs -- the
    # book below prices the under, the book above prices the over -- so taking
    # the nearest returned None for whichever side it could not speak to, even
    # when the other rung was sitting right there.
    for bl in sorted(rungs, key=lambda b: abs(b - leg.line)):
        if abs(bl - leg.line) > BOOK_LINE_TOLERANCE:
            continue
        m = rungs[bl]
        p = exact_side_prob(leg.line, leg.side, bl,
                            float(m["fair_prob_over"]), leg.stat)
        if p is None:
            continue
        leg.prob = p
        # A straddling rung gives the PP side's probability OUTRIGHT: the
        # book's "under 4.5" IS "PP under 5", with the push sitting outside
        # both. An EXACT line match instead gives the book's own devig, which
        # is conditional on that book's line not pushing. Flag which it is so
        # the push is not applied twice.
        leg._conditional = abs(bl - leg.line) < 1e-9
        leg.book_line = bl
        leg.n_books = m.get("n_books", 0)
        leg.dispersion = m.get("dispersion")
        if m.get("one_sided"):
            leg.note = "one-sided market: vig-haircut estimate, weaker than a devig"
        return leg

    # nothing could price this side; say which rungs exist and why they cannot
    near = min(rungs, key=lambda b: abs(b - leg.line))
    leg.book_line = near
    leg.n_books = rungs[near].get("n_books", 0)
    if float(leg.line).is_integer() and integer_valued(leg.stat):
        want = leg.line + 0.5 if leg.side == "over" else leg.line - 0.5
        leg.note = (f"{leg.side.upper()} {leg.line:g} needs a book line at "
                    f"{want:g}; have {sorted(rungs)}")
    else:
        leg.note = (f"no book line at {leg.line:g}; have {sorted(rungs)}")
    return leg


def attach_push_rates(legs: list[PricedLeg]) -> None:
    """Measure each pushable leg's push rate from the player's game log."""
    from batch_pickem.corr_bets import FALLBACK_PUSH_RATE, MIN_PUSH_GAMES
    api = None
    for l in legs:
        if l.push_from_books:
            # already pinned exactly by two straddling book rungs
            l.note = _join(l.note, f"push {l.push*100:.1f}% from the book's "
                                   f"{l.line-0.5:g}/{l.line+0.5:g} rungs")
            continue
        if not is_pushable(l.line, l.stat):
            l.push = 0.0
            continue
        series = _series_for(l)
        if series and len(series) >= MIN_PUSH_GAMES:
            l.push = round(sum(1 for v in series if abs(v - l.line) < 1e-9)
                           / len(series), 4)
            l.note = _join(l.note, f"push {l.push*100:.0f}% measured "
                                   f"({len(series)}g)")
        else:
            l.push = FALLBACK_PUSH_RATE
            l.note = _join(l.note, f"push {l.push*100:.0f}% assumed "
                                   f"(board median, no game log)")
    _to_unconditional(legs)


_wnba_logs = None


def _series_for(leg: PricedLeg) -> list[float] | None:
    """Per-game values for a leg, from whichever league provider has them.

    Only MLB was consulted before, so a WNBA leg silently fell through to the
    board-median push rate -- a number measured on a different league's board.
    That matters: a too-HIGH push flatters an entry, because push mass comes out
    of the losing side and is paid at the demoted multiplier instead of zero.
    """
    global _wnba_logs
    try:
        from batch_pickem.mlb_stats import MLBStats
        s = MLBStats().stat_series(leg.player, leg.stat)
        if s:
            return s
    except Exception:
        pass
    try:
        from batch_pickem.corr_providers import WNBAProvider
        prov = WNBAProvider()
        if _wnba_logs is None:
            _wnba_logs = prov._logs()
        d = prov._series(_wnba_logs, leg.player, leg.stat)
        if d:
            # CHRONOLOGICAL. The provider returns {game_id: value}, and dict
            # order is whatever the API happened to emit -- fine for a push
            # rate, which is order-free, but silently wrong for anything that
            # slices a "last N games" window. Unsorted, Juskaite's last 10 read
            # 10% over where the real last 10 are 50%. stats.wnba.com GAME_IDs
            # sort chronologically.
            return [v for _, v in sorted(d.items())]
    except Exception:
        pass
    return None


def _to_unconditional(legs: list[PricedLeg]) -> None:
    """Normalise every priced leg's `prob` to an OUTRIGHT win probability.

    Must run after push rates are known. Without this the two sources of `prob`
    mean different things and any joint calculation mixes them silently.
    """
    for l in legs:
        if l.prob is not None and l._conditional and l.push:
            l.prob = round(l.prob * (1.0 - l.push), 6)
        l._conditional = False


def _join(a: str, b: str) -> str:
    return f"{a}; {b}" if a else b


def parse_leg(text: str) -> PricedLeg:
    """'under CJ Abrams / Hitter Fantasy Score / 7'"""
    parts = [p.strip() for p in text.split("/")]
    if len(parts) != 3:
        raise ValueError(f"expected 'side player / stat / line', got: {text!r}")
    head, stat, line = parts
    side, _, player = head.partition(" ")
    side = side.strip().lower()
    if side not in ("over", "under"):
        raise ValueError(f"side must be over/under, got {side!r} in {text!r}")
    return PricedLeg(side=side, player=player.strip(), stat=stat,
                     line=float(line))


def report(legs: list[PricedLeg], mult: float | None) -> str:
    n = len(legs)
    out: list[str] = []
    age = _quote_age_minutes()
    out.append(f"book quotes: {MATCHED.name}, {age:.0f} min old"
               if age is not None else "book quotes: none on disk")
    if age is not None and age > MAX_QUOTE_AGE_MIN:
        out.append(f"  ** STALE ({age/60:.1f}h). Games in progress are not "
                   f"described by pre-game prices. Re-run the match for a "
                   f"live decision. **")
    out.append("")

    out.append(f"{'side':<6} {'player':<22} {'stat':<22} {'line':>6} "
               f"{'P(hit)':>8} {'push':>6} {'bks':>4}  note")
    out.append("-" * 108)
    for l in legs:
        # show the conditional rate: that is what the per-leg bar compares to
        p = f"{l.conditional*100:7.1f}%" if l.priced else "      --"
        pu = f"{l.push*100:5.0f}%" if l.push else "     -"
        out.append(f"{l.side:<6} {l.player[:22]:<22} {l.stat[:22]:<22} "
                   f"{l.line:6g} {p} {pu} {l.n_books:4d}  {l.note[:40]}")

    unpriced = [l for l in legs if not l.priced]
    if unpriced:
        out.append("")
        out.append(f"{len(unpriced)} of {n} legs have no usable book price.")
        out.append("An entry EV cannot be computed from a partial slip -- the")
        out.append("missing legs are not 50/50 by default, they are unknown.")
        return "\n".join(out)

    m = mult if mult is not None else POWER_MULT.get(n)
    if m is None:
        out.append(f"\nno payout multiplier known for a {n}-leg entry; "
                   f"pass --mult with what the app displays")
        return "\n".join(out)

    # `prob` is OUTRIGHT by this point, so LegProbs is built directly.
    # from_book_probability() would scale it by (1 - push) a second time.
    res = entry_ev([l.as_probs() for l in legs])
    # entry_ev prices the standard ladder; rescale if the app shows something else
    base = POWER_MULT.get(n, m)
    scale = m / base if base else 1.0
    payout = res["payout"] * scale
    ev = payout - 1.0

    indep = 1.0
    for l in legs:
        indep *= l.prob
    breakeven = 1.0 / indep if indep > 0 else float("inf")

    out.append("")
    out.append(f"entry: {n}-pick at {m:g}x"
               + (" (from the payout table)" if mult is None else " (as displayed)"))
    out.append(f"  P(all legs hit, no push) : {indep*100:.2f}%")
    out.append(f"  P(any leg pushes)        : {res['push_any']*100:.1f}%")
    out.append(f"  expected return          : {payout:.4f}x")
    out.append(f"  EV                       : {ev*100:+.1f}%")
    out.append(f"  breakeven multiplier     : {breakeven:.2f}x  "
               f"(app shows {m:g}x)")
    out.append("")
    verdict = "PLACE" if ev > 0 else "PASS"
    out.append(f"  >>> {verdict}"
               + ("" if ev > 0 else f" -- needs {breakeven:.2f}x to break even"))
    if any(l.push for l in legs):
        out.append("      a push demotes the entry a size (3-pick -> 3.0x, "
                   "2-pick -> 1.5x); it does not refund")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("legs", nargs="*", help="'side player / stat / line'")
    ap.add_argument("--mult", type=float, default=None,
                    help="multiplier the app displays (overrides the table)")
    ap.add_argument("--from-page", action="store_true",
                    help="price the slip the extension read off the screen")
    args = ap.parse_args()

    if args.from_page:
        from prediction.pickem_slip import load_latest
        got = load_latest()
        if not got:
            print("no slip captured. Build one on PrizePicks with the bridge "
                  "and extension running.")
            return
        slip, frame = got
        legs = [PricedLeg(side=l.side, player=l.player, stat=l.stat,
                          line=l.line) for l in slip.legs]
        if not legs:
            print("a slip was captured but no legs could be read from it:")
            for w in slip.warnings:
                print(f"  ! {w}")
            print("\nraw text follows -- paste it back if the parse is wrong:")
            print((frame.get("text") or "")[:1200])
            return
        for w in slip.warnings:
            print(f"! {w}")
        # The DISPLAYED multiplier beats the table. Tonight proved the table
        # cannot be inferred: 6.0x where it said 5.5x, and 3.6x on a promo.
        if args.mult is None and slip.multiplier:
            args.mult = slip.multiplier
    elif args.legs:
        legs = [parse_leg(t) for t in args.legs]
    else:
        ap.error("give legs, or --from-page to read the slip on screen")
    matched = _load_matched()
    for l in legs:
        price_leg(l, matched)
    attach_push_rates(legs)
    print(report(legs, args.mult))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
