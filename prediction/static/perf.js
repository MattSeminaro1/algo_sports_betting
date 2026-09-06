// Performance: money in, money out, over a chosen window.
//
// The ranges come from the server rather than being listed here, so the label
// on a chip and the cutoff the query used cannot disagree.

// Remembering the chosen range is a convenience, so every access is guarded:
// localStorage THROWS on access in a private window or when site data is
// blocked, and an exception here would take the whole page down over a
// preference.
function remembered(key, dflt){
  try { return localStorage.getItem(key) || dflt; } catch(e){ return dflt; }
}
function remember(key, val){
  try { localStorage.setItem(key, val); } catch(e){ /* not important enough */ }
}

let RANGE = remembered("perfRange", "30d");

function card(title, inner, note, noteCls){
  return `<div class="card"><div class="k" style="margin-bottom:10px">${title}</div>`
       + inner
       + (note ? `<div class="note ${noteCls||""}">${note}</div>` : "")
       + `</div>`;
}

function kv(k, v, cls){
  return `<div class="kv"><div class="k">${k}</div>
          <div class="v ${cls||""}">${v}</div></div>`;
}

const signClass = c => c>0 ? "good" : (c<0 ? "bad" : "");

function chips(ranges, active, months){
  const tabs = (ranges||[]).map(r =>
    `<a href="#" data-range="${r.key}" class="${r.key===active?'on':''}"
        >${r.label}</a>`).join("");

  // The month list comes from the DATA, so it shows exactly what the ledger
  // holds. An empty list means only trailing windows are offered, which is
  // honest: there is nothing to pick between.
  const opts = (months||[]).map(m =>
    `<option value="${m.key}"${m.key===active?" selected":""}
      >${esc(m.label)} · ${m.transactions} txn${
        m.entries ? `, ${m.entries} entries` : ""}</option>`).join("");
  const sel = opts
    ? `<select id="monthpick" class="qbtn" style="margin-left:6px">
         <option value="">by month…</option>${opts}</select>`
    : "";
  return `<nav class="chips">${tabs}${sel}</nav>`;
}

const STATUS_CLS = {hit:"good", missed:"bad", live:"warn", push:"dim",
                    unknown:"dim"};

function legRow(l){
  const cls = STATUS_CLS[l.status] || "dim";
  const side = l.side === "under" ? "LESS" : "MORE";
  // A decided leg shows its score, not a probability. Only the live ones get
  // priced, so only they have a number that means anything.
  const right = l.status === "live"
    ? (l.prob == null
        ? `<span class="dim">no book</span>`
        : `<b>${pct(l.prob)}</b>${l.n_books ? ` <span class="dim">${l.n_books}bk</span>` : ""}`)
    : `<span class="${cls}">${l.status}</span>`;
  const at = (l.score == null) ? "" :
    `<span class="dim"> · at ${l.score}</span>`;
  return `<tr>
    <td><span class="${cls}">●</span> ${esc(l.player||"")}
        <div class="note">${esc(l.stat||"")} ${side} ${l.line ?? "—"}${at}</div></td>
    <td class="num">${right}</td></tr>`;
}

function lineupCard(e){
  const legs = (e.legs||[]);
  const head = `<b>${e.n_legs||legs.length}-pick</b> · ${money(e.amount_bet_cents)}
     to win ${money(e.amount_to_win_cents)}
     <span class="note">${esc(e.sport||"")} ${esc(e.code||"")}</span>`;
  const tally = `<span class="good">${e.n_hit} hit</span>`
    + (e.n_live ? ` · <span class="warn">${e.n_live} live</span>` : "")
    + (e.n_missed ? ` · <span class="bad">${e.n_missed} missed</span>` : "");
  let foot;
  if(e.dead){
    foot = `<div class="note bad">dead — a leg has missed</div>`;
  } else if(e.still_needed != null){
    foot = `<div class="note">still needs <b>${pct(e.still_needed)}</b>
            (all ${e.n_live} live leg${e.n_live===1?"":"s"} hitting)</div>`;
  } else if(e.unpriced_live_legs){
    foot = `<div class="note warn">${e.unpriced_live_legs} live leg(s) have no
            book price, so the entry cannot be priced</div>`;
  } else {
    foot = `<div class="note good">all legs decided</div>`;
  }
  return `<div class="card"><div>${head}</div>
    <div class="note" style="margin:4px 0 8px">${tally}</div>
    <table class="mini"><tbody>${legs.map(legRow).join("")}</tbody></table>
    ${foot}</div>`;
}

function renderLineups(d){
  const el = document.getElementById("lineups");
  if(!el) return;
  const ls = (d && d.lineups) || [];
  if(d && d.error){ el.innerHTML = `<div class="card bad">${esc(d.error)}</div>`; return; }
  if(!ls.length){
    el.innerHTML = `<div class="card"><div class="k">Open lineups</div>
      <div class="empty">none open — open PrizePicks in Chrome to refresh</div></div>`;
    return;
  }
  el.innerHTML = `<div class="k" style="margin-bottom:8px">Open lineups</div>`
               + ls.map(lineupCard).join("");
}

// NO `const pct` HERE. shell.js already declares one, and two classic
// <script> tags share a single global lexical scope -- so a second
// `const pct` throws "Identifier 'pct' has already been declared", the whole
// of this file fails to evaluate, render() is never defined, and #root sits
// at "loading..." forever. The page looks hung and the console holds the only
// evidence.
//
// Use shell's pair: pct() is unsigned (a probability), sgn() is signed (a
// return). Both return an em dash on null.

// The verdict phrase decides the colour, not the ROI. A green +22% beside
// "not distinguishable from luck" is the page contradicting itself.
const VERDICT_CLS = {
  "unlikely to be luck alone": "good",
  "suggestive, far from established": "warn",
  "not distinguishable from luck": "dim",
  "not distinguishable": "dim", "unclear": "dim", "insufficient": "dim",
};

// The bootstrap interval, to scale, with the model's prediction on the same
// axis. Everything is positioned as a percentage of a shared domain, so the
// eye compares distances rather than trusting two numbers side by side.
function band(v){
  const lo = Math.min(v.p05, v.model_ev, 0), hi = Math.max(v.p95, v.observed, 0);
  const pad = (hi - lo) * 0.08 || 0.1;
  const x = r => ((r - (lo - pad)) / ((hi + pad) - (lo - pad)) * 100).toFixed(2);
  const covers = v.covers_model;
  return `<div class="band">
    <div class="axis"></div>
    <div class="span" style="left:${x(v.p05)}%;right:${(100-x(v.p95)).toFixed(2)}%"></div>
    <div class="mark zero" style="left:${x(0)}%"></div>
    <div class="mark model" style="left:${x(v.model_ev)}%"></div>
    <div class="mark" style="left:${x(v.observed)}%"></div>
    <div class="tag hi" style="left:${x(v.observed)}%">you ${sgn(v.observed)}</div>
    <div class="tag lo" style="left:${x(v.model_ev)}%">random ${sgn(v.model_ev)}</div>
    <div class="tag lo" style="left:${x(v.p05)}%">${sgn(v.p05)}</div>
    <div class="tag lo" style="left:${x(v.p95)}%">${sgn(v.p95)}</div>
  </div>
  <div class="note ${covers?'warn':''}">${covers
    ? `The band CONTAINS the random-entry baseline — on this much data the two
       are not yet separable.`
    : `The band clears the random-entry baseline, on ${v.n} entries.`}</div>`;
}

// Cumulative net, in cents, as a filled area with the break-even line drawn.
// Plotted against index rather than calendar date: the gaps between betting
// days carry no information and stretching the axis over them just flattens
// the shape that matters.
function spark(rows){
  const pts = rows.map(r => r.cum_cents);
  if(pts.length < 2) return "";
  const W = 300, H = 90, lo = Math.min(0, ...pts), hi = Math.max(0, ...pts);
  const span = (hi - lo) || 1;
  const X = i => (i / (pts.length - 1) * W).toFixed(2);
  const Y = v => (H - (v - lo) / span * (H - 6) - 3).toFixed(2);
  const line = pts.map((v,i) => `${i?"L":"M"}${X(i)} ${Y(v)}`).join(" ");
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
    <path class="fill" d="${line} L${W} ${Y(lo)} L0 ${Y(lo)} Z"/>
    <line class="zero" x1="0" y1="${Y(0)}" x2="${W}" y2="${Y(0)}"/>
    <path class="line" d="${line}"/></svg>`;
}

function splitTable(title, rows, labelFn){
  if(!rows || !rows.length) return "";
  return `<div style="flex:1;min-width:260px"><div class="k"
      style="margin-bottom:6px">${title}</div><table class="mini">
    <tr><th></th><th class="num">n</th><th class="num">won</th>
        <th class="num">staked</th><th class="num">roi</th></tr>`
    + rows.map(r => `<tr><td>${esc(labelFn(r.bucket))}</td>
        <td class="num">${r.n}</td><td class="num">${r.won}</td>
        <td class="num">${money(r.staked)}</td>
        <td class="num ${signClass(r.roi)}">${sgn(r.roi)}</td></tr>`).join("")
    + `</table></div>`;
}

// The analysis half of the page: what the record means, before what it was.
function insights(ins){
  if(!ins) return "";
  const s = ins.summary || {}, v = ins.verdict || {}, r = ins.reconcile || {};
  let h = "";

  // ---- the verdict, first, because a bare ROI is the thing that gets people
  // to raise their stake ----
  const cls = VERDICT_CLS[v.verdict] || "dim";
  h += card("Is this an edge yet?",
    `<div class="verdict ${cls}" style="font-size:20px">${esc(v.verdict||"—")}</div>`
    + `<div class="grid" style="margin-top:12px">`
    + kv("roi", sgn(s.roi), signClass(s.roi))
    + kv("net", money(s.net_cents), signClass(s.net_cents))
    + kv("settled", s.settled)
    // BOTH definitions, because the page renders both and they disagree.
    // "win rate" counts a clean win only; the streak card below counts a
    // partial win or a cash-out as a win too, and on this book that is 38.2%
    // beside 23 of 55. Neither is wrong -- a partial win did return money and
    // also did not hit -- so the page names them instead of choosing.
    + kv("win rate", s.win_rate==null ? "—" : (s.win_rate*100).toFixed(1)+"%")
    + (s.win_rate_any!=null && s.won_any !== s.won
        ? kv("…incl. partial / cash-out",
             (s.win_rate_any*100).toFixed(1)+"%", "dim")
        : "")
    + kv("p vs random", v.p_value==null ? "—" : v.p_value.toFixed(3),
         v.p_value!=null && v.p_value < 0.05 ? "good" : "")
    + kv("P(true roi < 0)", v.p_negative==null ? "—"
         : (v.p_negative*100).toFixed(0)+"%")
    + `</div>`
    + (v.p05!=null ? band(v) : "")
    + `<div class="note" style="margin-top:8px">${esc(v.why||"")}</div>`,
    esc(v.caveat||""), "warn");

  // ---- cumulative P&L ----
  const cum = ins.cumulative || [];
  if(cum.length){
    const last = cum[cum.length-1];
    h += card("Cumulative P&L",
      spark(cum)
      + `<div class="grid" style="margin-top:10px">`
      + kv("position", money(last.cum_cents), signClass(last.cum_cents))
      + kv("running roi", sgn(last.cum_roi), signClass(last.cum_roi))
      + kv("betting days", cum.length)
      + kv("best day", money(Math.max(...cum.map(c=>c.net_cents))), "good")
      + kv("worst day", money(Math.min(...cum.map(c=>c.net_cents))), "bad")
      + `</div>`,
      `Ordered by the day the entry was PLACED, not the day it paid — a chart
       ordered by payout makes a losing streak look like a flat line followed
       by a cliff. ${esc(cum[0].date)} → ${esc(last.date)}.`);
  }

  // ---- does the bet record account for the bank record? ----
  if(r.txn_returned_cents){
    const covg = r.entry_coverage;
    const short = covg!=null && covg < 0.95;
    h += card("Ledger vs entries",
      `<div class="grid">`
      + kv("ledger net", money(r.txn_net_cents), signClass(r.txn_net_cents))
      + kv("entries net", money(r.entry_net_cents), signClass(r.entry_net_cents))
      + kv("staked gap", money(r.staked_gap_cents), short?"warn":"")
      + kv("returned gap", money(r.returned_gap_cents), short?"warn":"")
      + kv("entries explain", covg==null ? "—" : (covg*100).toFixed(0)+"%",
           short ? "warn" : "good")
      + `</div>`,
      esc(r.note||"") + (short
        ? ` Every split below is computed on the ${(covg*100).toFixed(0)}% the
            entry rows cover, so read them as shape, not as totals.`
        : ""),
      short ? "warn" : "");
  }

  // ---- is the table we price with the table they pay? ----
  const pay = ins.payout || {};
  if(pay.n){
    const off = pay.ev_points || 0;
    // Optimistic is the dangerous direction: it inflates every recommendation
    // at once, so it gets the warning colour even when the gap is small.
    const cls = off > 0.01 ? "bad" : (off < -0.01 ? "warn" : "good");
    let rows = `<table class="mini">
      <tr><th>size</th><th class="num">n</th><th class="num">priced at</th>
          <th class="num">quoted median</th><th class="num">range</th>
          <th class="num">exact</th><th class="num">ev error</th></tr>`
      + (pay.rows||[]).map(r => `<tr>
          <td>${r.size}-pick${r.thin?' <span class="dim">thin</span>':''}</td>
          <td class="num">${r.n}</td>
          <td class="num">${r.model.toFixed(2)}x</td>
          <td class="num">${r.median.toFixed(2)}x</td>
          <td class="num dim">${r.min.toFixed(2)}–${r.max.toFixed(2)}</td>
          <td class="num">${(r.exact_share*100).toFixed(0)}%</td>
          <td class="num ${r.ev_points>0.01?'bad':''}">${sgn(-r.ev_points)}</td>
        </tr>`).join("") + `</table>`;

    const dm = pay.demotions || [];
    h += card("The payout table, audited",
      `<div class="verdict ${cls}" style="font-size:17px">${esc(pay.verdict)}</div>`
      + `<div class="note" style="margin:8px 0 4px">${esc(pay.why||"")}</div>`
      + rows
      + (dm.length ? `<div class="k" style="margin:16px 0 6px">Pushes that
          walked an entry down the ladder</div>`
          + `<table class="mini"><tr><th>placed</th><th></th>
              <th class="num">quoted</th><th class="num">paid</th>
              <th class="num">not received</th></tr>`
          + dm.map(d => `<tr><td>${esc((d.created_at||"").slice(0,10))}</td>
              <td>${d.size}-pick</td>
              <td class="num">${d.quoted.toFixed(2)}x</td>
              <td class="num">${d.paid.toFixed(2)}x</td>
              <td class="num bad">${money(d.cost_cents)}</td></tr>`).join("")
          + `</table>` : ""),
      `A push does not refund a leg — it removes it and re-prices the entry as
       the smaller one, so a 3-pick quoted at 6.0x pays 3.0x and still reports
       a perfect lineup.`
      + (dm.length ? ` That has cost ${money(pay.demotion_cost_cents)} across
         ${dm.length} entr${dm.length===1?"y":"ies"}, and a model that treats a
         push as a refund never sees it.` : "")
      + ` Protected and promo entries are excluded from the averages above:
          different ladder, different bet.`,
      off > 0.01 ? "warn" : "");
  }

  // ---- the quote spread the priced table sits inside ----
  const sp = (pay.spread || {});
  const sizes = Object.keys(sp).filter(k => sp[k].n >= 3);
  if(sizes.length){
    h += card("What the app actually quoted",
      `<table class="mini">
        <tr><th>size</th><th class="num">quotes</th><th class="num">worst</th>
            <th class="num">p10</th><th class="num">p25</th>
            <th class="num">median</th><th class="num">best</th>
            <th class="num">priced at</th></tr>`
      + sizes.map(k => { const d = sp[k]; return `<tr>
          <td>${k}-pick${d.usable?"":' <span class="dim">thin</span>'}</td>
          <td class="num">${d.n}</td>
          <td class="num bad">${d.min.toFixed(2)}x</td>
          <td class="num">${d.p10.toFixed(2)}x</td>
          <td class="num">${d.p25.toFixed(2)}x</td>
          <td class="num">${d.median.toFixed(2)}x</td>
          <td class="num good">${d.max.toFixed(2)}x</td>
          <td class="num dim">${d.priced==null?"—":d.priced.toFixed(2)+"x"}</td>
        </tr>`; }).join("") + `</table>`,
      `Every EV on the recommendations page is computed at the "priced at"
       column, which is the BEST end of this spread. The engine cannot predict
       which quote it will be offered — two identically composed all-standard
       3-picks came back at 6.00x and 5.50x — so slips there also carry what
       they are worth at the 25th percentile.`);
  }

  // ---- the one lead on why the quote moves ----
  const ev = pay.evidence || {};
  if(ev.n){
    const red = (ev.rows||[]).filter(r => r.reduced);
    h += card("Why the multiplier moved",
      `<div class="note">${esc(ev.why)}</div>`
      + `<table class="mini" style="margin-top:8px">
          <tr><th>placed</th><th></th><th class="num">quoted</th>
              <th class="num">priced</th><th>same-team pair</th></tr>`
      + (ev.rows||[]).map(r => `<tr>
          <td>${esc((r.created_at||"").slice(0,10))}</td>
          <td>${r.size}-pick <span class="dim">${esc((r.tiers||[]).join("/"))}</span></td>
          <td class="num ${r.reduced?'bad':''}">${r.quoted.toFixed(2)}x</td>
          <td class="num dim">${r.priced==null?"—":r.priced.toFixed(2)+"x"}</td>
          <td class="note">${(r.same_team_pairs||[]).map(p =>
              `${esc(p.team)}: ${esc((p.stats||[]).join(" × "))}`).join("; ")
              || '<span class="dim">none</span>'}</td>
        </tr>`).join("") + `</table>`,
      `${red.length} of ${ev.n} were quoted below the priced table. Tier
       composition does not separate them. The only pattern so far: the reduced
       entries held same-team pairs whose stats overlap MECHANICALLY (a run
       scored is part of Hits+Runs+RBIs), while a same-team pair with unrelated
       stats was quoted in full. That is three pairs — a lead, not a rule.`);
  }

  // ---- the real bankroll, not an inference from deposit counting ----
  const cr = ins.credit || {}, crs = ins.credit_series || [];
  if(cr.n){
    // Balance, not P&L, so the y-axis floor is a true zero and the
    // zero-touches are visible as the thing they are.
    const pts = crs.map(p => p.credit_at_time_cents);
    h += card("Account balance, every ledger row",
      spark(crs.map(p => ({cum_cents: p.credit_at_time_cents})))
      + `<div class="grid" style="margin-top:10px">`
      + kv("now", money(cr.current_cents))
      + kv("peak", money(cr.peak_cents))
      + kv("average", money(Math.round(cr.mean_cents)))
      + kv("hit $0", `${cr.times_at_zero}×`,
           cr.share_at_zero > 0.2 ? "warn" : "")
      + kv("rows", cr.n)
      + `</div>`,
      `PrizePicks records the balance on every transaction, so this is the one
       bankroll figure that is measured rather than inferred — and it
       reconciles: the balance falls by exactly the stake on every entry.
       <b>${esc(cr.why||"")}</b>, which is what the ${
         (ins.behavior&&ins.behavior.funding&&ins.behavior.funding.n)||0}
       deposits are: the account is not a bankroll being managed, it is topped
       up to fund the next entry. A fractional-bankroll staking rule needs a
       balance that survives between bets.`,
      cr.share_at_zero > 0.2 ? "warn" : "");
  }

  // ---- how the betting behaved, as opposed to how it did ----
  const bh = ins.behavior || {};
  if(bh.funding && bh.funding.n){
    const f = bh.funding, stk = bh.staking || {}, dep = bh.deposits || {},
          lag = bh.settle_lag || {};
    h += card("How the betting was run",
      `<div class="grid">`
      + kv("deposits", f.n)
      + kv("deposited", money(f.total_cents))
      + kv("average", money(f.avg_cents))
      + kv("per week", f.per_week==null ? "—" : f.per_week.toFixed(1))
      + kv("median settle", lag.median_h==null ? "—"
           : lag.median_h.toFixed(1)+"h")
      + `</div>`
      + (stk.pattern ? `<div style="margin-top:12px"><div class="k"
          style="margin-bottom:6px">Stake against the previous result</div>
          <table class="mini">
            <tr><th></th><th class="num">n</th><th class="num">mean</th>
                <th class="num">median</th></tr>`
          + ["after_win","after_loss"].filter(k => stk[k]).map(k => `<tr>
              <td>${k.replace("_"," ").replace("after","after a")}</td>
              <td class="num">${stk[k].n}</td>
              <td class="num">${money(stk[k].mean_cents)}</td>
              <td class="num">${money(stk[k].median_cents)}</td></tr>`).join("")
          + `</table><div class="note">${esc(stk.pattern)}</div></div>` : "")
      + (dep.verdict ? `<div class="note" style="margin-top:10px">
          Deposits: ${esc(dep.verdict)}.</div>` : ""),
      `Descriptive. ${f.n} deposits across ${f.days_with_a_deposit} days is
       near-daily funding rather than one float being drawn down, which is
       worth knowing because a fractional-bankroll staking rule needs a
       bankroll that persists between entries.`
      + (dep.note ? ` ${esc(dep.note)}` : ""));
  }

  // ---- what the account still cannot answer ----
  const gap = ins.leg_gap || [];
  if(gap.length){
    const legs = gap.reduce((a,g) => a + (g.want - g.have), 0);
    h += card("Legs not yet fetched",
      `<div class="grid">`
      + kv("entries", gap.length)
      + kv("legs missing", legs, "warn")
      + kv("oldest", esc((gap[gap.length-1].created_at||"").slice(0,10)))
      + `</div>`,
      `The ledger names every leg of every entry, so the linkage is stored —
       but a leg only becomes a player and a line through a signed-in fetch,
       and ${legs} of them are still just ids. Until they land, nothing here
       can say WHICH leg lost an entry. Run
       <code>python -m prediction.pp_account --login</code>.`,
      "warn");
  }

  // ---- splits and streaks ----
  const st = ins.streaks || {};
  const splits = splitTable("By entry size", ins.by_size, b => `${b}-pick`)
               + splitTable("By sport", ins.by_sport, b => b || "unknown");
  if(splits){
    h += card("Splits",
      `<div class="grid" style="align-items:flex-start">${splits}</div>`
      + `<div class="grid" style="margin-top:14px">`
      + kv("longest win run", st.longest_win)
      + kv("longest loss run", st.longest_loss, st.longest_loss>=6?"bad":"")
      + kv("current", st.current ? `${st.current.length} ${st.current.kind}` : "—",
           st.current ? (st.current.kind==="won"?"good":"bad") : "")
      + `</div>`,
      `Buckets with a handful of entries are kept rather than hidden — a
       1-entry bucket at +1100% is honest, and dropping it would imply the
       split was exhaustive.`);
  }

  // ---- by hour placed ----
  // Shipped WITH its test rather than as a standalone number: the best hour
  // is +142 points ahead of the rest, which is the most exciting-looking
  // split on this page and the one most likely to be a hot week wearing a
  // clock face.
  const hr = ins.by_hour || {};
  if((hr.hours || []).length){
    h += card("By hour placed",
      `<table><thead><tr><th>hour</th><th class="num">n</th>
       <th class="num">staked</th><th class="num">roi</th></tr></thead><tbody>`
      + hr.hours.map(r => `<tr${r.trusted ? "" : ` class="dim"`}>
          <td>${String(r.hour).padStart(2,"0")}:00${
              r.trusted ? "" : ` <span class="dim">(thin)</span>`}</td>
          <td class="num">${r.n}</td>
          <td class="num">${money(r.staked_cents)}</td>
          <td class="num ${signClass(r.roi)}">${r.roi==null?"—":sgn(r.roi)}</td>
          </tr>`).join("")
      + `</tbody></table>`
      + (hr.p_value==null ? ""
         : `<div class="grid" style="margin-top:12px">`
           + kv("best hour", `${String(hr.best_hour).padStart(2,"0")}:00`)
           + kv("gap vs rest", sgn(hr.gap), signClass(hr.gap))
           + kv("p", hr.p_value.toFixed(3),
                hr.significant ? "good" : "")
           + kv("selection corrected",
                hr.selection_corrected ? "yes" : `no — 1 of ${hr.n_buckets}`,
                "dim")
           + `</div>`)
      + `<div class="note" style="margin-top:8px">${esc(hr.why||"")}</div>`,
      esc(hr.caveat||""), "warn");
  }
  return h;
}

function render(d){
  const root = document.getElementById("root");
  const sub  = document.getElementById("sub");
  if(d.error){ root.innerHTML = `<div class="card bad">${d.error}</div>`; return; }

  // The range-dependent cards come FIRST, directly under the control that
  // changes them. They used to sit below nine cards of whole-history analysis,
  // so clicking 7d/30d/90d moved nothing in the visible part of the page and
  // the control looked broken. It was not -- it just governed nothing you
  // could see without scrolling past 22,000 characters.
  let h = chips(d.ranges, d.range, d.months);

  // ---- deposits and withdrawals ----
  if(d.transactions_available){
    const cov = d.coverage || {};
    const months = (cov.months || []).length;
    h += card("Money in and out",
      `<div class="grid">`
      + kv("deposited", money(d.deposits_cents))
      + kv("withdrawn", money(d.withdrawals_cents))
      + kv("net in", money(d.net_deposited_cents), signClass(-d.net_deposited_cents))
      + kv("deposits", d.n_deposits)
      + kv("withdrawals", d.n_withdrawals)
      + `</div>`,
      // The ledger pages by MONTH, so these totals cover the months that were
      // fetched and no others. Saying which stops a partial figure being read
      // as lifetime.
      (months
        ? `ledger covers ${months} month${months===1?"":"s"}: ${esc(cov.first)}
           → ${esc(cov.last)}. /member_transactions pages by month, so anything
           earlier is simply not fetched yet — these are not lifetime totals.`
        : "")
      + (d.other ? ` ${d.other.n} row(s) worth ${money(d.other.cents)} did not map
                    to a known type and are excluded from both totals.` : ""),
      "warn");

    h += card("Betting, from the ledger",
      `<div class="grid">`
      + kv("staked", money(d.ledger_staked_cents))
      + kv("returned", money(d.ledger_returned_cents))
      + kv("net", money(d.ledger_net_cents), signClass(d.ledger_net_cents))
      + kv("ROI", d.ledger_roi==null ? "—" : pct(d.ledger_roi),
           d.ledger_roi==null ? "" : signClass(d.ledger_roi))
      + `</div>`,
      `stakes and payouts move money inside the account, so they are kept out
       of deposited/withdrawn above. This is the more complete betting record —
       the ledger has every entry, the entries table only what a capture saw.`);
  } else {
    // An empty result and a missing feed both render as zero. Say which.
    h += card("Money in and out",
      `<div class="empty">no transaction history yet</div>`,
      `PrizePicks has no transactions endpoint in anything captured so far, so
       deposits and withdrawals cannot be itemised. Open your cashier /
       transaction history page once in Chrome with the extension running and
       it will be captured — until then only the lifetime total below is
       known.`, "warn");
    if(d.account && d.account.deposited_cents!=null){
      h += card("Lifetime, from the account",
        `<div class="grid">`
        + kv("deposited (lifetime)", money(d.account.deposited_cents))
        + kv("won (lifetime)", money(d.account.won_cents))
        // Withdrawn has its own cell rather than being silently absent, so the
        // hole in the picture is visible where the number belongs.
        + kv("withdrawn", `<span class="dim">not reported</span>`)
        + kv("balance", money(d.account.credit_cents))
        + kv("withdrawable", money(d.account.withdrawable_cents))
        + `</div>`,
        `these are lifetime totals from /users/current and ignore the window
         above — they cannot be filtered by date, and "deposited" cannot be
         netted against cash-outs because withdrawals are not reported`);
    }
  }

  // ---- entries in the same window ----
  // "staked" is the SETTLED, NON-VOID stake -- the ROI denominator. Voided and
  // free entries are shown beside it rather than folded in, because both are
  // reasons the headline number is not simply "what happened to my money":
  // a void was never a bet, and a free entry earned a return with nothing at
  // risk. The page showed +3.1% and +22.1% at once while neither was labelled.
  const caveats = [];
  if(d.voided) caveats.push(
    `${d.voided} voided (${money(d.voided_cents)} returned) — a refund is not a
     loss, so it is in neither side of ROI`);
  if(d.free_entries) caveats.push(
    `${d.free_entries} placed at zero stake — the return counts, the stake
     cannot, so ROI is flattered by risk that was never taken`);
  h += card(`Entries · ${d.label}`,
    `<div class="grid">`
    + kv("placed", d.entries)
    + kv("settled", d.settled)
    + kv("staked", money(d.settled_stake_cents))
    + kv("open", money(d.open_stake_cents))
    + kv("returned", money(d.returned_cents))
    + kv("net", money(d.net_cents), signClass(d.net_cents))
    + kv("ROI", d.roi==null ? "—" : pct(d.roi),
         d.roi==null ? "" : signClass(d.roi))
    + (d.voided ? kv("voided", d.voided, "dim") : "")
    + (d.free_entries ? kv("free", d.free_entries, "dim") : "")
    + `</div>`,
    d.entries === 0 ? "no entries in this window"
      : (d.settled === 0 ? "nothing settled in this window, so ROI has no denominator"
         : caveats.join(" · ")));

  // ---- the ledger itself ----
  const txns = d.transactions || [];
  if(txns.length){
    // Deposits and withdrawals in their OWN columns rather than one signed
    // amount: the two are read differently, and a column you scan down is the
    // point of a ledger.
    h += card("Deposits &amp; withdrawals",
      `<table><thead><tr><th>date</th><th class="num">deposited</th>
       <th class="num">withdrawn</th><th>status</th><th>method</th>
       </tr></thead><tbody>`
      + txns.map(t => `<tr>
          <td>${esc((t.created_at||"").slice(0,10))}</td>
          <td class="num">${t.kind==="deposit" ? money(t.amount_cents) : ""}</td>
          <td class="num good">${t.kind==="withdrawal" ? money(t.amount_cents) : ""}</td>
          <td class="dim">${esc(t.status||"—")}</td>
          <td class="dim">${esc(t.method||"—")}${
              t.kind==="other" ? ` <span class="warn">(${esc(t.kind)})</span>` : ""}</td>
          </tr>`).join("")
      + `</tbody></table>`);
  }

  // Everything below here is measured over the WHOLE archive and does not
  // move with the range chips. That is deliberate -- a confidence interval or
  // a payout audit computed over "last 7 days" of parlays is a number with no
  // content, and letting the picker shrink the sample invites hunting for a
  // window where the record looks good. Said out loud, because a section that
  // silently ignores the control above it reads as a bug.
  const whole = insights(d.insights);
  if(whole){
    h += `<div class="banner" style="margin-top:18px">
        <b>Whole history below</b> — the range buttons above do not apply.
        A bootstrap interval or a payout audit over seven days of parlays
        would be noise with decimals, so these are always measured over
        everything.
      </div>` + whole;
  }

  root.innerHTML = h;
  root.querySelectorAll(".chips a").forEach(a => {
    a.onclick = ev => {
      ev.preventDefault();
      RANGE = a.dataset.range;
      remember("perfRange", RANGE);
      tick();
    };
  });
  const mp = document.getElementById("monthpick");
  if(mp) mp.onchange = () => {
    // The blank option is the label, not a range. Selecting it falls back to
    // the last trailing window rather than fetching "".
    RANGE = mp.value || "30d";
    remember("perfRange", RANGE);
    tick();
  };

  const st = d.stats || {};
  sub.textContent = st.snapshot_age_s == null
    ? "nothing polled yet — run: python -m prediction.pp_account"
    : `${st.entries||0} entries stored · last polled ${ageTxt(st.snapshot_age_s)} ago`;
}

const esc = s => String(s==null?"":s).replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

async function tick(){
  try{
    render(await (await fetch(`/api/performance?range=${encodeURIComponent(RANGE)}`,
                              {cache:"no-store"})).json());
  }catch(e){
    document.getElementById("sub").textContent = "not reachable";
  }
}

// Open lineups poll far faster than the money summary: a live leg's book price
// moves minute to minute, and this is the half you watch during a game.
async function tickLineups(){
  try{ renderLineups(await (await fetch("/api/lineups",{cache:"no-store"})).json()); }
  catch(e){ /* leave the last render up rather than blanking it */ }
}

tick(); setInterval(tick, 60000);
tickLineups(); setInterval(tickLineups, 15000);
