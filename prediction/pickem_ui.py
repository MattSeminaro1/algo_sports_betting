"""Live slip evaluation in a browser window, updating as you build.

    python -m prediction.pickem_ui        # then open http://127.0.0.1:8789

A SEPARATE WINDOW, NOT AN OVERLAY. Drawing this onto the PrizePicks page would
mean writing to their DOM -- which breaks the read-only rule the rest of this
extension keeps, and is far more detectable than reading, since injected nodes
are visible to any script that looks. A local page costs nothing on either
count: put it on a second monitor, or side by side.

The bridge writes slip_latest.json whenever the slip changes. A worker thread
watches that file, re-prices on change, and the page polls the cached result --
so the HTTP handler never blocks on an MLB API call, and a slow game-log lookup
cannot stall the display.

WHAT IT WILL MOSTLY SAY. On the measured board no standard leg clears the
per-leg bar alone, so the honest answer is usually PASS. The value is being told
that before you submit, not after.
"""

from __future__ import annotations

import argparse
import datetime
import http.server
import json
import socketserver
import sys
import threading
import time
from pathlib import Path

from batch_pickem.payouts import POWER_MULT
from batch_pickem.price_slip import (MAX_QUOTE_AGE_MIN, PricedLeg, _load_matched,
                                     _quote_age_minutes, attach_push_rates,
                                     price_leg)
from batch_pickem.pushes import LegProbs, entry_ev, from_book_probability
from prediction.pickem_slip import SLIP_LATEST, parse_text

HOST, PORT = "127.0.0.1", 8789
POLL_S = 1.0

_state: dict = {"status": "waiting", "ts": None, "legs": [], "detail": ""}
_lock = threading.Lock()
# Pricing a leg hits the MLB API for push rates, so results are memoised by leg
# identity. A slip being edited re-sends constantly and would otherwise re-query
# on every keystroke.
_cache: dict[tuple, PricedLeg] = {}


def _price(side: str, player: str, stat: str, line: float) -> PricedLeg:
    key = (side, player.lower(), stat.lower(), line)
    if key in _cache:
        return _cache[key]
    leg = PricedLeg(side=side, player=player, stat=stat, line=line)
    price_leg(leg, _load_matched())
    attach_push_rates([leg])
    _cache[key] = leg
    return leg


def _combo_ev(legs: list[PricedLeg], mult: float) -> dict | None:
    if any(not l.priced for l in legs):
        return None
    # `prob` is OUTRIGHT after attach_push_rates normalises it, so the push must
    # not be applied again here.
    res = entry_ev([l.as_probs() for l in legs])
    base = POWER_MULT.get(len(legs), mult)
    scale = mult / base if base else 1.0
    payout = res["payout"] * scale
    joint = 1.0
    for l in legs:
        joint *= l.prob
    return {"ev": payout - 1.0, "payout": payout, "joint": joint,
            "push_any": res["push_any"],
            "breakeven": (1.0 / joint) if joint > 0 else None}


def evaluate() -> dict:
    """Read, parse and price the current slip."""
    if not SLIP_LATEST.exists():
        return {"status": "waiting",
                "detail": "No slip captured yet. Open PrizePicks with the "
                          "extension loaded and add a player."}
    frame = json.loads(SLIP_LATEST.read_text(encoding="utf-8"))
    slip = parse_text(frame.get("text") or "", frame.get("sides"))
    mult = slip.multiplier or POWER_MULT.get(len(slip.legs)) or 0.0

    age = _quote_age_minutes()
    out = {
        "status": "ok",
        "ts": frame.get("ts"),
        "multiplier": slip.multiplier,
        "n_legs": len(slip.legs),
        "warnings": slip.warnings,
        "book_age_min": round(age) if age is not None else None,
        "stale": bool(age is not None and age > MAX_QUOTE_AGE_MIN),
        "bar": (1.0 / mult) ** (1.0 / len(slip.legs)) if mult and slip.legs else None,
    }
    if not slip.legs:
        out["status"] = "empty"
        out["detail"] = "A slip is on screen but no legs could be read from it."
        return out

    sides_known = all(l.side for l in slip.legs)
    rows = []
    for l in slip.legs:
        entry = {"player": l.player, "stat": l.stat, "line": l.line,
                 "side": l.side, "sides": {}}
        for s in ("over", "under"):
            p = _price(s, l.player, l.stat, l.line)
            entry["sides"][s] = {
                "prob": p.prob, "push": p.push, "n_books": p.n_books,
                "note": p.note, "conditional": p.conditional,
            }
        rows.append(entry)
    out["legs"] = rows

    if sides_known:
        legs = [_price(l.side, l.player, l.stat, l.line) for l in slip.legs]
        out["entry"] = _combo_ev(legs, mult)
        out["combo"] = None
    else:
        # sides unread: price every combination and surface the best, so the
        # display is useful before the selection markers are available
        best = None
        import itertools
        for combo in itertools.product(("over", "under"), repeat=len(slip.legs)):
            legs = [_price(s, l.player, l.stat, l.line)
                    for s, l in zip(combo, slip.legs)]
            r = _combo_ev(legs, mult)
            if r and (best is None or r["ev"] > best[1]["ev"]):
                best = (combo, r)
        if best:
            out["entry"] = best[1]
            out["combo"] = list(best[0])
    return out


def _worker(stop: threading.Event) -> None:
    last_mtime = None
    while not stop.is_set():
        try:
            mt = SLIP_LATEST.stat().st_mtime if SLIP_LATEST.exists() else None
            if mt != last_mtime:
                last_mtime = mt
                res = evaluate()
                with _lock:
                    _state.clear()
                    _state.update(res)
        except Exception as e:  # noqa: BLE001 -- the display must survive anything
            with _lock:
                _state.clear()
                _state.update({"status": "error",
                               "detail": f"{type(e).__name__}: {e}"})
        stop.wait(POLL_S)


PAGE = """<!doctype html>
<meta charset="utf-8"><title>Slip Monitor</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  :root{--bg:#f6f7f9;--fg:#14161a;--dim:#666e7a;--card:#fff;--line:#e2e5ea;
        --good:#0a7d3f;--bad:#b3261e;--warn:#8a6d00;--accent:#2f6feb}
  @media (prefers-color-scheme:dark){:root:not([data-theme=light]){
        --bg:#0f1115;--fg:#e8eaed;--dim:#9aa3af;--card:#171a20;--line:#262b33;
        --good:#38d17a;--bad:#ff6b5e;--warn:#e8b923;--accent:#6f9dff}}
  *{box-sizing:border-box}
  body{margin:0;padding:18px;background:var(--bg);color:var(--fg);
       font:14px/1.45 ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
  h1{font-size:15px;margin:0 0 2px;letter-spacing:.02em}
  .sub{color:var(--dim);font-size:12px;margin-bottom:14px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:10px;
        padding:14px;margin-bottom:12px}
  .verdict{font-size:30px;font-weight:700;letter-spacing:.06em}
  .ev{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}
  .good{color:var(--good)}.bad{color:var(--bad)}.warn{color:var(--warn)}
  .dim{color:var(--dim)}
  table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
  th{text-align:left;font-weight:600;font-size:11px;text-transform:uppercase;
     letter-spacing:.06em;color:var(--dim);padding:0 8px 6px 0;
     border-bottom:1px solid var(--line)}
  td{padding:8px 8px 8px 0;border-bottom:1px solid var(--line);vertical-align:top}
  tr:last-child td{border-bottom:0}
  .num{text-align:right;font-variant-numeric:tabular-nums}
  .pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;
        border:1px solid var(--line)}
  .sel{background:var(--accent);color:#fff;border-color:transparent;font-weight:600}
  .grid{display:flex;gap:22px;flex-wrap:wrap}
  .kv{min-width:120px}.kv .k{font-size:11px;color:var(--dim);text-transform:uppercase;
      letter-spacing:.06em}.kv .v{font-size:17px;font-variant-numeric:tabular-nums}
  .banner{border-left:3px solid var(--warn);padding:8px 12px;margin-bottom:12px;
          background:var(--card);border-radius:0 8px 8px 0;font-size:13px}
  .note{font-size:11px;color:var(--dim)}
  .wrap{overflow-x:auto}
</style>
<h1>Slip Monitor</h1>
<div class="sub" id="sub">connecting…</div>
<div id="root"></div>
<script>
const pct = v => v==null ? "—" : (v*100).toFixed(1)+"%";
const sgn = v => (v>=0?"+":"")+(v*100).toFixed(1)+"%";
function render(d){
  const sub=document.getElementById("sub"), root=document.getElementById("root");
  if(d.status!=="ok"){
    sub.textContent = new Date().toLocaleTimeString();
    root.innerHTML = `<div class="card dim">${d.detail||d.status}</div>`;
    return;
  }
  const when = d.ts ? new Date(d.ts).toLocaleTimeString() : "—";
  sub.textContent = `slip read ${when} · ${d.n_legs} legs · `
    + (d.multiplier?`${d.multiplier}× displayed`:"multiplier unread");
  let h="";
  if(d.stale) h += `<div class="banner"><b>Book quotes are ${d.book_age_min} min old.</b>
     Pre-game prices do not describe a game already under way.</div>`;
  (d.warnings||[]).forEach(w=>{h+=`<div class="banner">${w}</div>`});
  if(d.combo) h += `<div class="banner">Sides not readable from the page — showing the
     <b>best</b> of ${1<<d.n_legs} combinations. Reload the extension for the real one.</div>`;

  const e=d.entry;
  if(e){
    const good=e.ev>0;
    h += `<div class="card"><div class="grid">
      <div class="kv"><div class="k">verdict</div>
        <div class="verdict ${good?'good':'bad'}">${good?'PLACE':'PASS'}</div></div>
      <div class="kv"><div class="k">EV</div>
        <div class="ev ${good?'good':'bad'}">${sgn(e.ev)}</div></div>
      <div class="kv"><div class="k">P(all hit)</div><div class="v">${pct(e.joint)}</div></div>
      <div class="kv"><div class="k">breakeven</div>
        <div class="v">${e.breakeven?e.breakeven.toFixed(2)+"×":"—"}</div></div>
      <div class="kv"><div class="k">displayed</div>
        <div class="v">${d.multiplier?d.multiplier.toFixed(2)+"×":"—"}</div></div>
      <div class="kv"><div class="k">P(any push)</div><div class="v">${pct(e.push_any)}</div></div>
    </div></div>`;
  } else {
    h += `<div class="card"><span class="bad" style="font-weight:600">
      NO PRICE</span> — at least one leg has no usable book quote, so an entry EV
      cannot be computed. A missing leg is unknown, not 50/50.</div>`;
  }

  h += `<div class="card wrap"><table><thead><tr>
    <th>leg</th><th>stat</th><th class="num">line</th>
    <th class="num">MORE</th><th class="num">LESS</th>
    <th class="num">push</th><th class="num">bar</th><th>note</th>
    </tr></thead><tbody>`;
  const bar=d.bar;
  d.legs.forEach((l,i)=>{
    const chosen = l.side || (d.combo?d.combo[i]:null);
    const cell=(s)=>{
      const o=l.sides[s]||{}, on=(chosen===s);
      const c = o.conditional;
      const cls = c==null?"dim":(bar&&c>bar?"good":"bad");
      return `<td class="num"><span class="${on?'pill sel':''} ${cls}">${pct(c)}</span></td>`;
    };
    const push=l.sides.over&&l.sides.over.push;
    const note=(l.sides[chosen||"over"]||{}).note||"";
    h+=`<tr><td><b>${l.player}</b></td><td>${l.stat}</td>
        <td class="num">${l.line}</td>${cell("over")}${cell("under")}
        <td class="num">${push?pct(push):"—"}</td>
        <td class="num dim">${bar?pct(bar):"—"}</td>
        <td class="note">${note}</td></tr>`;
  });
  h+=`</tbody></table><div class="note" style="margin-top:8px">
     Percentages are conditional on a decision being reached (pushes removed).
     Green clears the per-leg bar for this entry size; a push demotes the entry
     one size rather than refunding.</div></div>`;
  root.innerHTML=h;
}
async function tick(){
  try{ render(await (await fetch("/api/slip",{cache:"no-store"})).json()); }
  catch(e){ document.getElementById("sub").textContent="bridge/UI not reachable"; }
}
tick(); setInterval(tick, 1000);
</script>
"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/api/slip"):
            with _lock:
                body = json.dumps(_state).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
        else:
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # keep the console for slip events only
        pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    ap = argparse.ArgumentParser(description="live slip monitor")
    ap.add_argument("--port", type=int, default=PORT)
    args = ap.parse_args()

    stop = threading.Event()
    t = threading.Thread(target=_worker, args=(stop,), daemon=True)
    t.start()
    with Server((HOST, args.port), Handler) as srv:
        print(f"slip monitor -> http://{HOST}:{args.port}")
        print("keep `python -m prediction.pickem_bridge` running alongside this.")
        print("Ctrl-C to stop.")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
