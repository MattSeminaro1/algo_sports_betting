"""Run the batch, capture what it WOULD push, and diff it against Elixir's.

    python -m run.compare_push              # run the batch, capture, compare
    python -m run.compare_push --reuse      # compare against the last capture
    python -m run.compare_push --elixir-only

THE POINT: batch_pickem/daily.py and BoardLive.Recommendations.Shortlist look
at the same board and are supposed to reach the same conclusions. They did
not, for a long time, and nobody could see it because the two outputs were
never put side by side -- one landed on a phone at 17:00 and the other landed
on a phone at some other time, and comparing them meant remembering.

This writes both to disk so the difference is a diff rather than a memory.

THE PUSH IS INTERCEPTED, NOT SENT. `_notify_phone` is monkeypatched before
the batch runs, so this captures the exact title and body it built without
delivering a second copy to the phone. Running a comparison should never look
like a real recommendation arriving.

The batch is run with --no-scrape: it reuses data/board_latest.jsonl and
data/matched_latest.jsonl rather than opening Chrome. Both must be from today
or the batch refuses Section 1 on its own -- see `_matched_fresh`.
"""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "comparisons"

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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--reuse", action="store_true",
                    help="do not re-run the batch; use the last capture")
    ap.add_argument("--elixir-only", action="store_true")
    ap.add_argument("--live", action="store_true",
                    help="compare against the RUNNING node instead of the "
                         "current tree (answers 'what is deployed doing', "
                         "not 'did my change work')")
    a = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    batch = None
    if not a.elixir_only:
        if a.reuse and (OUT / "_batch.json").exists():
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
          f"from {elixir['props']} states  [{where}]")
    print(f"        {elixir['title']}")
    print(f"\nwritten to {OUT}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
