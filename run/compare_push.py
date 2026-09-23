"""Diff what batch_pickem recommended against what the app would push.

    python -m run.compare_push                              # re-run the batch
    python -m run.compare_push --reuse                      # last capture
    python -m run.compare_push --from-report --live --record  # the daily job
    python -m run.compare_push --elixir-only

THE POINT: batch_pickem/daily.py and BoardLive.Recommendations.Shortlist look
at the same board and are supposed to reach the same conclusions. They did
not, for a long time, and nobody could see it because the two outputs were
never put side by side -- one landed on a phone at 17:00 and the other landed
on a phone at some other time, and comparing them meant remembering.

COUNTING PLAYS IS NOT COMPARING THEM. Two reports of "3 plays" that share no
leg are not agreement, and for weeks the counts were all that was compared.
`parse_legs` reads the picks back out of both messages and `diff_legs` sorts
them into agreed / CONFLICT / batch-only / elixir-only. Conflict is the one
to read first: the same prop, opposite sides, so one of them is wrong about
the direction of the edge rather than merely about what is worth sending.

TWO WAYS TO GET THE BATCH'S SIDE, and the scheduled job uses the second:

  * `capture_batch` re-runs daily.py with `_notify_phone` monkeypatched, so
    the message is built and never delivered. Right for an interactive check;
    wrong for a scheduled one, because daily.py exists to push and a second
    run either suppresses that notification or sends it twice.
  * `capture_report` reads the report the 17:00 run already wrote. Costs
    nothing and touches no phone. `--from-report`.

ONLY MEANINGFUL WHILE BOTH SIDES SEE ONE SLATE. Run 20 minutes after the
batch they share a board; run six hours later the games have started, the
live node's pool has rolled over to tomorrow, and the diff measures the clock.
Over MAX_REPORT_AGE_H the run says so loudly and stores the age, so a stale
row in the series can be told from a real disagreement.

`--record` writes the diff to `push_comparisons` (shared/comparestore.py) and
a runlog row, turning a one-off comparison into a series: is the gap closing,
did a change help, and -- once the legs are graded -- which of them was right.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "comparisons"

# ---------------------------------------------------------------------------
# READING LEGS BACK OUT OF THE TWO MESSAGES.
#
# Counting plays only says how MANY each side offered. The substantive
# question is WHICH -- two reports of "3 plays" that share no leg are not
# agreement. The two write legs differently, because neither was written to be
# parsed:
#
#     batch   "     - Abimelec Ortiz: MORE 0.5 Total Bases (WSN)  [FLASH]"
#     elixir  "  - Austin Hedges Under 0.5 Total Bases  (MED, 4 books)"
#
# Both reduce to (player, side, line, stat). MORE/LESS is Over/Under said
# differently; the trailing team, tier tag and book count are annotations, not
# part of the pick.
# ---------------------------------------------------------------------------
_BATCH_LEG = re.compile(
    r"^\s*-\s+(?P<player>.+?):\s+(?P<side>MORE|LESS)\s+"
    r"(?P<line>-?\d+(?:\.\d+)?)\s+(?P<stat>.+?)\s*$")

_ELIXIR_LEG = re.compile(
    r"^\s*-\s+(?P<player>.+?)\s+(?P<side>Over|Under)\s+"
    r"(?P<line>-?\d+(?:\.\d+)?)\s+(?P<stat>.+?)\s*$")

_SIDE = {"MORE": "Over", "LESS": "Under", "Over": "Over", "Under": "Under"}


def _clean_stat(text: str) -> str:
    """Drop the annotations both formats hang off the end of a stat."""
    # "Total Bases (WSN)  [FLASH]" -> "total bases"
    text = re.split(r"\s{2,}", text)[0]
    text = re.sub(r"\s*\[[^\]]*\]\s*$", "", text)
    text = re.sub(r"\s*\((?:[A-Z]{2,4}|[^)]*books?[^)]*)\)\s*$", "", text)
    return text.strip().lower()


def parse_legs(body: str, which: str) -> list[dict]:
    """Every leg in one message, normalised for comparison."""
    from shared.names import name_key

    pattern = _BATCH_LEG if which == "batch" else _ELIXIR_LEG
    out, seen = [], set()
    for raw in (body or "").splitlines():
        # A leg line always starts with "- " after whitespace. Anything else
        # is a heading or a caveat and must not be coerced into a pick.
        if not raw.lstrip().startswith("- "):
            continue
        m = pattern.match(raw)
        if not m:
            continue
        stat = _clean_stat(m.group("stat"))
        if not stat:
            continue
        leg = {
            "player": m.group("player").strip(),
            "key": name_key(m.group("player")),
            "side": _SIDE[m.group("side")],
            "line": float(m.group("line")),
            "stat": stat,
        }
        ident = (leg["key"], leg["side"], leg["line"], leg["stat"])
        if ident in seen:        # one player may appear in several entries
            continue
        seen.add(ident)
        out.append(leg)
    return out


def diff_legs(batch_legs: list[dict], elixir_legs: list[dict]) -> dict:
    """Agreement between two sets of picks.

    CONFLICT IS THE CATEGORY THAT MATTERS. `batch_only` and `elixir_only` are
    usually a universe difference -- a book one side does not query, a promo
    line the matcher cannot see. A conflict is the two systems reading the
    SAME prop and pointing opposite ways, which means one of them is wrong
    about the direction of the edge.
    """
    def by_prop(legs):
        return {(leg["key"], leg["stat"]): leg for leg in legs}

    b_prop, e_prop = by_prop(batch_legs), by_prop(elixir_legs)
    agreed, conflict, batch_only, elixir_only = [], [], [], []

    for k, leg in b_prop.items():
        other = e_prop.get(k)
        if other is None:
            batch_only.append(leg)
        elif other["side"] == leg["side"] and other["line"] == leg["line"]:
            agreed.append(leg)
        else:
            conflict.append({**leg, "elixir_side": other["side"],
                             "elixir_line": other["line"]})
    for k, leg in e_prop.items():
        if k not in b_prop:
            elixir_only.append(leg)

    return {"agreed": agreed, "conflict": conflict,
            "batch_only": batch_only, "elixir_only": elixir_only}

# Elixir's release launcher. rpc runs in the LIVE node, so the comparison uses
# the same Universe the real push would -- not a fresh process with an empty
# pool, which would always answer "nothing to send".
BOARD_LIVE = ROOT / "phx" / "board_live" / "_build" / "prod" / "rel" / "board_live" / "bin" / "board_live.bat"

_PROBE = r'''
all = BoardLive.Recommendations.Universe.all()
sl = BoardLive.Recommendations.Shortlist.build(all)
{title, body} = BoardLive.Recommendations.Shortlist.to_message(sl)
stats = BoardLive.Recommendations.Universe.stats()
IO.puts("PROPS " <> Integer.to_string(stats.props))
IO.puts("PLAYS " <> Integer.to_string(length(sl.plays)))
IO.puts("POSITIVE " <> Integer.to_string(Map.get(sl, :positive_count, 0)))
IO.puts("TITLE " <> title)
IO.puts("---BODY---")
IO.puts(body)
'''


def capture_batch() -> dict:
    """Run the batch with its phone push intercepted, returning title/body."""
    # A separate process, because daily.py runs at import-and-main scale and
    # leaves module-global state (_PLAYS, _DROPS) behind that a second caller
    # in the same interpreter would inherit.
    harness = OUT / "_harness.py"
    harness.parent.mkdir(parents=True, exist_ok=True)
    harness.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        # The harness lives under data/, so the repo root is not on sys.path
        # the way it is for `python -m`. Put it there before the import.
        f"sys.path.insert(0, r'{ROOT}')\n"
        "from batch_pickem import daily\n"
        "captured = {}\n"
        "def fake(today, concentration):\n"
        "    # Rebuild exactly what _notify_phone would have posted, without\n"
        "    # posting it. Mirrors that function's own body construction.\n"
        "    plays = daily._selected_plays()\n"
        "    n_pos = sum(1 for p in plays if p.ev > 0)\n"
        "    blocks = []\n"
        "    if plays:\n"
        "        if n_pos == 0:\n"
        "            blocks.append('!! NOTHING IS +EV TODAY -- best available only, all under breakeven.')\n"
        "        for i, p in enumerate(plays, 1):\n"
        "            tag = '' if p.ev > 0 else '  [UNDER BREAKEVEN]'\n"
        "            head = (f'#{i}  [{p.confidence}]  {p.ev:+.0%} EV  |  {p.n_legs}-leg  '\n"
        "                    f'|  need {p.breakeven:.1f}x+{daily._lock_tag(p)}{tag}')\n"
        "            blocks.append(head + '\\n' + '\\n'.join(f'  - {l}' for l in p.legs))\n"
        "        body = '\\n\\n'.join(blocks)\n"
        "    else:\n"
        # THE DIAGNOSIS IS THE POINT OF AN EMPTY RUN. daily.py's
        # _no_plays_diagnosis separates 'nothing was ever built' from
        # 'entries were built and then all dropped' -- different problems
        # behind the same bare sentence. Without it a comparison read as
        # 'the batch found nothing' when the real answer was '21 entries,
        # all already locked'.
        "        body = 'No entries could be built today.'\n"
        "        body += '\\n' + '\\n'.join(daily._no_plays_diagnosis())\n"
        "    if concentration:\n"
        "        body += f'\\n\\n!! {concentration}'\n"
        "    if not plays:\n"
        "        title = f'PrizePicks {today}: no entries'\n"
        "    elif n_pos == 0:\n"
        "        title = f'PrizePicks {today}: no +EV ({len(plays)} shown)'\n"
        "    else:\n"
        "        title = f'PrizePicks {today}: {n_pos} +EV play(s), best {plays[0].ev:+.0%}'\n"
        "    captured.update(title=title, body=body, plays=len(plays), positive=n_pos)\n"
        "daily._notify_phone = fake\n"
        "sys.argv = ['daily', '--no-scrape']\n"
        "daily.main()\n"
        "Path(sys.argv[0])\n"
        f"Path(r'{(OUT / '_batch.json').as_posix()}').write_text(json.dumps(captured), encoding='utf-8')\n",
        encoding="utf-8",
    )

    print("running batch_pickem.daily --no-scrape (push intercepted)...")
    r = subprocess.run([sys.executable, "-u", str(harness)], cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode != 0:
        print(r.stdout[-3000:], file=sys.stderr)
        print(r.stderr[-3000:], file=sys.stderr)
        raise SystemExit("batch run failed")

    path = OUT / "_batch.json"
    if not path.exists():
        print(r.stdout[-3000:], file=sys.stderr)
        raise SystemExit("batch produced no capture")
    return json.loads(path.read_text(encoding="utf-8"))


def capture_report(date: str | None = None) -> dict:
    """The batch's TOP PLAYS from the report it already wrote.

    WHY NOT RE-RUN THE BATCH. `capture_batch` runs daily.py again with the
    push intercepted, which is right for an interactive check and wrong for a
    scheduled one: the batch's whole purpose is to push, and a second run
    either suppresses that notification or sends it twice. The 17:00 run
    already wrote everything needed to `data/reports/daily_<date>.txt`, so the
    comparison reads that and costs nothing.
    """
    date = date or datetime.date.today().isoformat()
    path = ROOT / "data" / "reports" / f"daily_{date}.txt"
    if not path.exists():
        raise FileNotFoundError(
            f"no batch report for {date} at {path} -- "
            f"has batch_pickem.daily run today?")

    # HOW OLD THE REPORT IS, because the comparison is only meaningful while
    # both sides are looking at the same slate. Run 20 minutes after the batch
    # they see one board; run six hours later the games have started, the live
    # node's pool has rolled over to tomorrow, and the diff reads as total
    # disagreement when it is only drift. Measured on the first real run:
    # a 17:00 report against a 23:00 node shared zero legs and conflicted on
    # none of them -- two different slates, not two different opinions.
    age_h = (datetime.datetime.now().timestamp() - path.stat().st_mtime) / 3600.0

    text = path.read_text(encoding="utf-8", errors="replace")
    # Everything between the TOP PLAYS heading and the next section.
    body, started = [], False
    for line in text.splitlines():
        if line.startswith("== TOP PLAYS"):
            started = True
            continue
        if started and line.startswith("== ") and body:
            break
        if started:
            body.append(line)
    plays = sum(1 for line in body if re.match(r"^\d+\.\s+\[", line))
    positive = sum(1 for line in body
                   if re.match(r"^\d+\.\s+\[", line) and "+" in line.split("EV")[0]
                   and "UNDER BREAKEVEN" not in line)
    return {"title": f"PrizePicks {date} (from report)",
            "body": "\n".join(body).strip(),
            "plays": plays, "positive": positive, "date": date,
            "age_h": round(age_h, 2)}


# Beyond this the two sides are no longer looking at the same slate, so the
# leg diff describes the clock rather than the systems. Generous: the job runs
# 20 minutes after the batch, and a late batch should still compare.
MAX_REPORT_AGE_H = 3.0


BOARD_LIVE_DIR = ROOT / "phx" / "board_live"


def capture_elixir_offline() -> dict:
    """Render the push from board.db, without the running node.

    WHY THIS IS THE DEFAULT. Asking the live node compares the batch against
    whatever is DEPLOYED, which on this box can be several commits behind --
    so a diff would keep re-measuring code that was already fixed, and read as
    "still broken". The offline path runs the CURRENT tree against the same
    board, which is what "did my change work" actually means.

    Use --live to compare against what is really running, which is the
    different and also useful question.
    """
    r = subprocess.run(
        ["cmd", "/c", "mix", "board_live.shortlist_preview"],
        cwd=str(BOARD_LIVE_DIR), capture_output=True, text=True,
        encoding="utf-8", errors="replace")
    out = r.stdout or ""
    if "TITLE:" not in out:
        print(out[-2000:], file=sys.stderr)
        print((r.stderr or "")[-2000:], file=sys.stderr)
        raise SystemExit("offline preview failed")

    title = ""
    body_lines = []
    meta = {"props": 0, "plays": 0, "positive": 0}
    seen_title = False
    for line in out.splitlines():
        if line.startswith("pool: "):
            # "pool: 3684 (prop, book) states from the last 12h, 1 promo leg(s)"
            meta["props"] = int(line.split()[1])
        elif line.startswith("plays: "):
            parts = line.replace("(", " ").replace(")", " ").split()
            meta["plays"] = int(parts[1])
            if "+EV:" in line:
                meta["positive"] = int(line.split("+EV:")[1].split(")")[0].strip())
        elif line.startswith("TITLE: "):
            title = line[len("TITLE: "):].strip()
            seen_title = True
        elif seen_title:
            body_lines.append(line)

    return {"title": title, "body": "\n".join(body_lines).strip(), **meta}


def capture_elixir() -> dict:
    """Ask the RUNNING node what it would push right now."""
    probe = OUT / "_probe.exs"
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_text(_PROBE, encoding="utf-8")

    r = subprocess.run(
        [str(BOARD_LIVE), "rpc", f'Code.eval_file("{probe.as_posix()}")'],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = r.stdout or ""
    if "---BODY---" not in out:
        print(out[-2000:], file=sys.stderr)
        print(r.stderr[-2000:], file=sys.stderr)
        raise SystemExit("could not reach the running board_live node")

    head, body = out.split("---BODY---", 1)
    meta = {}
    for line in head.splitlines():
        for key in ("PROPS", "PLAYS", "POSITIVE", "TITLE"):
            if line.startswith(key + " "):
                meta[key.lower()] = line[len(key) + 1:].strip()
    return {
        "title": meta.get("title", ""),
        "body": body.strip(),
        "props": int(meta.get("props", 0) or 0),
        "plays": int(meta.get("plays", 0) or 0),
        "positive": int(meta.get("positive", 0) or 0),
    }


def _parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--reuse", action="store_true",
                    help="do not re-run the batch; use the last capture")
    ap.add_argument("--elixir-only", action="store_true")
    ap.add_argument("--live", action="store_true",
                    help="compare against the RUNNING node instead of the "
                         "current tree (answers 'what is deployed doing', "
                         "not 'did my change work')")
    ap.add_argument("--from-report", action="store_true",
                    help="read the batch's own daily report instead of "
                         "re-running it -- what the scheduled job uses, so "
                         "the real phone push is never suppressed")
    ap.add_argument("--date", help="slate date for --from-report (YYYY-MM-DD)")
    ap.add_argument("--record", action="store_true",
                    help="store the diff in push_comparisons")
    return ap.parse_args(argv)


def _compare(a) -> dict:
    """The whole comparison. Returns the metrics for the runlog."""
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    slate = a.date or datetime.date.today().isoformat()

    batch = None
    if not a.elixir_only:
        if a.from_report:
            try:
                batch = capture_report(a.date)
            except FileNotFoundError as e:
                # A SKIP, NOT A FAILURE. The batch is not scheduled on this
                # box, so "no report today" is the ordinary state and must not
                # light up the doctor's task check every morning.
                print(e, file=sys.stderr)
                return {"skipped": "no batch report"}
            slate = batch["date"]
        elif a.reuse and (OUT / "_batch.json").exists():
            batch = json.loads((OUT / "_batch.json").read_text(encoding="utf-8"))
            print("reusing the last batch capture")
        else:
            batch = capture_batch()

    elixir = capture_elixir() if a.live else capture_elixir_offline()

    if batch:
        (OUT / f"batch_{stamp}.txt").write_text(
            batch["title"] + "\n\n" + batch["body"], encoding="utf-8")
    (OUT / f"elixir_{stamp}.txt").write_text(
        elixir["title"] + "\n\n" + elixir["body"], encoding="utf-8")

    print()
    if batch:
        print(f"BATCH   {batch['plays']} plays ({batch['positive']} +EV)")
        print(f"        {batch['title']}")
    where = "live node" if a.live else "current tree, offline"
    print(f"ELIXIR  {elixir['plays']} plays ({elixir['positive']} +EV) "
          f"from {elixir.get('props', 0)} states  [{where}]")
    print(f"        {elixir['title']}")

    if batch:
        d = diff_legs(parse_legs(batch["body"], "batch"),
                      parse_legs(elixir["body"], "elixir"))
        age = batch.get("age_h")
        stale = age is not None and age > MAX_REPORT_AGE_H
        if stale:
            print(f"\n!! the batch report is {age:.1f}h old (limit "
                  f"{MAX_REPORT_AGE_H}h). The games it priced have moved on, "
                  f"so the leg diff below is measuring the CLOCK, not the two "
                  f"systems. Compare within a few minutes of the batch run.")
        print(f"\nLEGS    {len(d['agreed'])} agreed, {len(d['conflict'])} CONFLICT, "
              f"{len(d['batch_only'])} batch-only, "
              f"{len(d['elixir_only'])} elixir-only")
        for leg in d["agreed"]:
            print(f"  ==  {leg['player']} {leg['side']} {leg['line']} {leg['stat']}")
        # Opposite sides on one prop: both cannot be right, so this is the
        # line worth reading first on any given day.
        for leg in d["conflict"]:
            print(f"  !!  {leg['player']} {leg['stat']}: batch {leg['side']} "
                  f"{leg['line']} vs elixir {leg['elixir_side']} "
                  f"{leg['elixir_line']}")
        for leg in d["batch_only"]:
            print(f"  B   {leg['player']} {leg['side']} {leg['line']} {leg['stat']}")
        for leg in d["elixir_only"]:
            print(f"  E   {leg['player']} {leg['side']} {leg['line']} {leg['stat']}")

        if a.record:
            from shared import comparestore

            comparestore.record({
                "slate_date": slate,
                "source": "live" if a.live else "tree",
                "batch_plays": batch["plays"],
                "batch_positive": batch["positive"],
                "batch_title": batch["title"],
                "elixir_plays": elixir["plays"],
                "elixir_positive": elixir["positive"],
                "elixir_props": elixir.get("props", 0),
                "elixir_title": elixir["title"],
                "agreed": len(d["agreed"]), "conflict": len(d["conflict"]),
                "batch_only": len(d["batch_only"]),
                "elixir_only": len(d["elixir_only"]),
                "report_age_h": age,
                "legs": d,
            })
            print(f"\nrecorded to push_comparisons ({slate})")

        metrics = {"slate": slate, "report_age_h": age, "stale": stale,
                   "agreed": len(d["agreed"]), "conflict": len(d["conflict"]),
                   "batch_only": len(d["batch_only"]),
                   "elixir_only": len(d["elixir_only"]),
                   "batch_plays": batch["plays"],
                   "elixir_plays": elixir["plays"]}
    else:
        metrics = {"elixir_plays": elixir["plays"]}

    print(f"\nwritten to {OUT}")
    return metrics


def main() -> int:
    a = _parse_args()
    if not a.record:
        _compare(a)
        return 0

    # THE RUNLOG MUST WRAP THE WORK, NOT THE BOOKKEEPING.
    #
    # It used to wrap only the final rec.update(), which measured nothing and
    # -- far worse -- recorded nothing when the work FAILED: a live node that
    # would not answer killed the process before the block was ever entered,
    # so the one row built to notice a failure was never written. Found by a
    # duration of 0.0s on a run that does an rpc to that node.
    from shared import runlog

    with runlog.track("push_compare") as rec:
        rec.update(**_compare(a))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
