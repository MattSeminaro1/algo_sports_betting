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
# "20 Pts+Rebs+Asts", "0.5 Runs", "2.5 Pitcher Strikeouts"
LINE_STAT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s+(.{2,40})$")
MULT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*x$", re.I)
MONEY_RE = re.compile(r"^\$\s*(\d+(?:\.\d+)?)$")
# "3 Picks", "2 Picks"
PICKS_RE = re.compile(r"^(\d+)\s+picks?$", re.I)
# league/team subtitle: "WNBA - SEA", "MLB - ATH"
TEAM_RE = re.compile(r"^[A-Z0-9]{2,10}\s*[-–]\s*[A-Z0-9]{2,5}$")


@dataclass
class SlipLeg:
    side: str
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
            l.player and l.stat and l.line is not None for l in self.legs)


def parse_text(text: str) -> Slip:
    """Turn the slip panel's innerText into legs."""
    lines = [l.strip() for l in (text or "").split("\n")]
    lines = [l for l in lines if l]
    slip = Slip()

    # locate side tokens; each anchors one leg
    idx_sides = [i for i, l in enumerate(lines)
                 if l.lower() in SIDE_MAP]

    for i in idx_sides:
        side = SIDE_MAP[lines[i].lower()]

        # the "<line> <stat>" row is normally just after the side token;
        # fall back to just before it if the layout differs
        line_val = stat = None
        for j in list(range(i + 1, min(i + 4, len(lines)))) + \
                 list(range(i - 1, max(i - 4, -1), -1)):
            m = LINE_STAT_RE.match(lines[j])
            if m and not PICKS_RE.match(lines[j]):
                line_val, stat = float(m.group(1)), m.group(2).strip()
                break
        if line_val is None:
            slip.warnings.append(f"no line/stat found near '{lines[i]}' (#{i})")
            continue

        # player name: nearest preceding line that is not a team subtitle,
        # a side token, a money figure or a line/stat row
        player = None
        for j in range(i - 1, max(i - 6, -1), -1):
            cand = lines[j]
            if (cand.lower() in SIDE_MAP or TEAM_RE.match(cand)
                    or MONEY_RE.match(cand) or MULT_RE.match(cand)
                    or LINE_STAT_RE.match(cand) or PICKS_RE.match(cand)):
                continue
            if len(cand) < 2 or len(cand) > 40:
                continue
            player = cand
            break
        if not player:
            slip.warnings.append(f"no player name found above '{lines[i]}'")
            continue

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
    slip = parse_text(frame.get("text") or "")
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
        print(f"  {l.side:<6} {l.player[:24]:<24} {l.stat[:22]:<22} {l.line:g}")
    for w in slip.warnings:
        print(f"  ! {w}")
    if slip.legs:
        print("\nprice it with:")
        args = " ".join(f'"{l.as_arg()}"' for l in slip.legs)
        mult = f" --mult {slip.multiplier:g}" if slip.multiplier else ""
        print(f"  python -m batch_pickem.price_slip {args}{mult}")


if __name__ == "__main__":
    _main()
