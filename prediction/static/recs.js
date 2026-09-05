// Recommendations: best single legs, and the slips worth placing.
//
// Reads /api/recommendations. The scan lives server-side because it is a
// whole-board sweep -- thousands of legs against the book consensus -- and
// shipping that to a phone to compute would be absurd.
//
// TWO NUMBERS THAT MUST STAY TOGETHER
// The candidates are what the BOOKS say about tonight. The "measured" card is
// what actually happened across the graded archive. Shown alone, the first is
// a list of bets; shown next to the second, it is a list of bets beside the
// evidence that this board has historically paid -26%. The page shows the
// second first, on purpose.

// Result text is player names and stat labels from a feed; escaping is not
// optional just because the feed is usually well behaved.
function esc(s){
  return String(s==null?"":s).replace(/[&<>"']/g, c => ({
    "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
  }[c]));
}
// The multiplier a slip is priced at is the BEST one in a spread the engine
// cannot predict: two identically-composed all-standard 3-picks on this
// account came back 6.00x and 5.50x. So every slip carries what it is worth
// if the quote comes in at the 25th percentile instead of the top.
//
// `robust` is the only honest gate. A slip positive at the priced multiplier
// and negative at p25 is a bet on getting a good quote, not a bet on the legs.
function evBand(b){
  if(!b) return "";
  const s = v => (v>0?"+":"") + (v*100).toFixed(1) + "%";
  const cls = b.robust ? "good" : "bad";
  return `<div class="note" style="margin-top:4px">
    if quoted at the 25th percentile (${b.mult.p25.toFixed(2)}x rather than
    ${b.mult.priced.toFixed(2)}x):
    <span class="${cls}">${s(b.p25)}</span>
    <span class="dim">· worst seen ${b.mult.p10.toFixed(2)}x → ${s(b.p10)}
    · ${b.n} quotes</span>
    ${b.robust ? "" : ` <b class="bad">— positive only at the best quote</b>`}
  </div>`;
}

// Which (relationship, tier) combinations have EARNED the right to use
// stat-pair detail, and the split-half r that earned it. Shown because the
// interesting rows are the refusals: pooled r=0.971 licenses same_player, but
// split per tier that is a demon result and the standard tier -- the one the
// builder bets -- has no testable pairs at all.
function repTable(c){
  const rows = c.replication || [];
  if(!rows.length) return "";
  const seen = rows.filter(r => r.n_pairs > 0 || r.r != null);
  if(!seen.length) return "";
  return `<div class="k" style="margin:16px 0 6px">Is stat-pair detail
      allowed here?</div>
    <table class="mini"><tr><th>relationship</th><th>tier</th>
      <th class="num">split-half r</th><th class="num">pairs</th>
      <th>detail</th></tr>`
    + seen.map(r => `<tr>
        <td>${esc(r.rel)}</td>
        <td>${r.tier === "*" ? "<i>all pooled</i>" : esc(r.tier)}</td>
        <td class="num ${r.r != null && r.r >= (c.min_r||0.7)
                         ? "good" : "dim"}">${
          r.r == null ? "cannot test" : r.r.toFixed(3)}</td>
        <td class="num dim">${r.n_pairs}</td>
        <td class="${r.licensed ? "good" : "dim"}">${
          r.licensed ? "used" : "refused &mdash; coarse lift instead"}</td>
      </tr>`).join("")
    + `</table>
    <div class="note">A licence earned in one tier does not extend to another.
      Stat-pair detail is used only where THAT tier's own split-half clears
      ${(c.min_r||0.7).toFixed(2)} on enough pairs to mean something; anywhere
      else the coarser relationship lift is used instead.</div>`;
}

// The cheapest edge search there is -- no book needed -- shown beside the bar
// it would have to clear. Either alone misleads: a deviation without the bar
// looks like a strategy, and the bar without the search looks arbitrary.
function edgeSearch(e){
  if(!e || e.error || !e.verdict) return "";
  const pc = v => v==null ? "—" : (v*100).toFixed(1) + "%";
  const rows = (e.top||[]).map(r => `<tr>
      <td>${esc(r.bucket)}</td>
      <td class="num dim">${r.games}</td>
      <td class="num">${pc(r.over_rate)}</td>
      <td class="num ${r.flagged ? "warn" : "dim"}">${
        r.z==null ? "—" : (r.z>0?"+":"") + r.z.toFixed(2)}</td>
    </tr>`).join("");

  // The bar, at the quote actually offered rather than the priced one.
  const bars = Object.entries(e.required||{}).filter(([, v]) => v).map(
    ([n, v]) => {
      const p = v.p25 || v.priced;
      return `<tr><td>${n}-pick</td>
        <td class="num dim">${p.mult ? p.mult.toFixed(2)+"x" : "—"}</td>
        <td class="num">${pc(p.per_leg)}</td>
        <td class="num">${pc(v.actual)}</td>
        <td class="num bad">${p.gap==null ? "—" : "+"+(p.gap*100).toFixed(1)+"pt"}</td>
      </tr>`;
    }).join("");

  return `<div class="k" style="margin:16px 0 6px">Is any stat not a coin
      flip?</div>
    <div class="note" style="margin-bottom:6px">${esc(e.verdict)}</div>`
    + (rows ? `<table class="mini"><tr><th>stat</th><th class="num">games</th>
        <th class="num">over</th><th class="num">z</th></tr>${rows}</table>` : "")
    + (bars ? `<div class="k" style="margin:14px 0 6px">And the bar it would
        have to clear</div>
        <table class="mini"><tr><th>entry</th><th class="num">quote</th>
          <th class="num">need / leg</th><th class="num">board gives</th>
          <th class="num">shortfall</th></tr>${bars}</table>` : "")
    + `<div class="note">${esc(e.note||"")}. The bar uses the 25th-percentile
        quote, not the priced multiplier — that is where a marginal entry
        actually lands about a quarter of the time.</div>`;
}

function card(title, inner, note){
  return `<div class="card"><div class="k" style="margin-bottom:10px">${title}</div>`
       + inner + (note ? `<div class="note">${note}</div>` : "") + `</div>`;
}

function legRow(l){
  const side = l.side === "under" ? "LESS" : "MORE";
  const edge = l.edge==null ? "—" : sgn(l.edge);
  return `<tr>
    <td><b>${l.player||""}</b><div class="note">${l.league||""} · ${l.stat||""}</div></td>
    <td class="num">${l.line ?? "—"}</td>
    <td>${side}</td>
    <td class="num">${pct(l.prob)}</td>
    <td class="num ${l.edge>0?'good':(l.edge<0?'bad':'')}">${edge}</td>
    <td class="num dim">${l.n_books ?? "—"}</td>
    <td class="dim">${ageTxt(l.age_seconds)}</td>
  </tr>`;
}

function render(d){
  const root = document.getElementById("root");
  const sub = document.getElementById("sub");
  if(d.error){
    root.innerHTML = card("Not available yet",
      `<div class="empty">${d.error}</div>`,
      d.how || "");
    sub.textContent = "waiting on the scan";
    return;
  }

  let h = "";

  // Measured history first. A candidate list read without it is a list of
  // bets; read with it, it is a list of bets beside what this board has
  // actually paid.
  const m = d.measured || {};
  if(m.legs){
    const tiers = (m.tiers||[]).map(t =>
      `<tr><td>${t.tier}
         <span class="dim">${t.forced ? "over only" : esc(t.sides||"")}</span></td>
       <td class="num">${pct(t.over_rate)}</td>
       <td class="num ${t.forced && t.best_side_rate < 0.2 ? "bad" : ""}"
           >${pct(t.best_side_rate)}</td>
       <td class="num dim">${(t.n||0).toLocaleString()}</td></tr>`).join("");
    // A row whose multiplier has never been quoted is an assumption sitting
    // beside two measurements. Dim it and say so, rather than letting the
    // 4-pick and 5-pick read like the 2-pick and 3-pick.
    const evs = (m.ev||[]).map(e => {
      const un = e.corroborated === false;
      return `<tr${un ? ' class="dim"' : ''}><td>${e.label}${
          un ? ' <span class="pill warn">unverified</span>' : ''}</td>
       <td class="num dim">${e.breakeven==null?"—":e.breakeven.toFixed(2)+"x"}</td>
       <td class="num" title="${esc(e.quote_note||"")}">${e.pays.toFixed(1)}x${
          un ? "" : ` <span class="dim">(${e.quotes})</span>`}</td>
       <td class="num ${un ? "dim" : (e.ev>0?'good':'bad')}">${sgn(e.ev)}</td></tr>`;
    }).join("");
    h += card("What this board has actually paid",
      `<table><thead><tr><th>tier</th><th class="num">over</th>
       <th class="num">takeable side</th>
       <th class="num">legs</th></tr></thead><tbody>${tiers}</tbody></table>
       <div style="height:10px"></div>
       <table><thead><tr><th>entry</th><th class="num">breakeven</th>
       <th class="num">pays</th><th class="num">EV</th></tr></thead>
       <tbody>${evs}</tbody></table>`
      + edgeSearch(m.edge),
      `${m.legs.toLocaleString()} graded legs over ${m.dates} slate date(s). `
      + `EV uses the MEASURED standard rate, so it holds regardless of what the `
      + `payout table implies. A leg needs ${pct(m.leg_bar)} for a 3-pick to break even. `
      + `<b>Rows marked unverified</b> use a multiplier this account has never `
      + `been quoted — only 2- and 3-picks have been. The published table is `
      + `not a constant even where it can be checked (3-picks priced at 6.00x `
      + `were quoted 3.25x to 6.20x), so it is not more reliable on sizes it `
      + `cannot. `
      + `<b>Tiers are split by which sides the board allowed</b> — "over" is the `
      + `rate the over landed, which is the rate your BET landed only where the `
      + `over was takeable. Demons blended together read 19.4%, an average of `
      + `an over-only population at 9.1% and a both-sides one at 27.7% that `
      + `describes neither. Which side carries the demon payout is not in the `
      + `data, so a high both-sides number is not a bet.`);
  }

  const legs = d.singles || [];
  h += card("Best single legs",
    legs.length
      ? `<table><thead><tr><th>leg</th><th class="num">line</th><th>side</th>
         <th class="num">P</th><th class="num">edge</th><th class="num">books</th>
         <th>age</th></tr></thead><tbody>`
        + legs.map(legRow).join("") + `</tbody></table>`
      : `<div class="empty">nothing clears the bar right now</div>`,
    d.singles_note || "");

  // --- what the archive says about legs moving together ---
  const c = d.correlations || {};
  if(c.lifts){
    const rows = Object.entries(c.lifts).map(([rel, v]) => {
      const rep = (c.replicates||[]).includes(rel);
      const n = (c.pairs||{})[rel];
      const st = (c.stability||{})[rel];
      // Both halves, because the spread is often the size of the effect:
      // same_team is 1.049 pooled from halves at 1.030 and 1.074.
      const halves = st
        ? `<span class="${st.same_side ? "dim" : "warn"}">${
            st.half_a.toFixed(3)} / ${st.half_b.toFixed(3)}${
            st.same_side ? "" : " — flips around 1.0"}</span>`
        : `<span class="dim">&mdash;</span>`;
      return `<tr><td><b>${esc(rel)}</b>
          <div class="note">${rep
            ? "stat-pair detail replicates, and is used"
            : "pooled value only &mdash; per-stat detail did not replicate"}</div></td>
        <td class="num ${v>1.02?'good':(v<0.98?'bad':'dim')}">${v.toFixed(3)}</td>
        <td class="num">${halves}</td>
        <td class="num dim">${n?n.toLocaleString():"&mdash;"}</td></tr>`;
    }).join("");
    // The same relationship across tiers. Shown because the SPREAD is the
    // point: these are not four estimates of one number.
    const byTier = c.by_tier || {};
    const tierNames = Object.keys(byTier);
    const rels = Object.keys(c.lifts);
    const tierTable = tierNames.length > 1
      ? `<div class="k" style="margin:16px 0 6px">The same lift, per tier</div>
         <table class="mini"><tr><th>tier</th>`
        + rels.map(r => `<th class="num">${esc(r)}</th>`).join("")
        + `</tr>`
        + tierNames.map(t => `<tr>
            <td>${t === "*" ? "<i>all pooled</i>" : esc(t)}
              ${t === c.tier ? '<span class="pill sel">used</span>' : ""}</td>`
            + rels.map(r => {
                const v = (byTier[t]||{})[r];
                return `<td class="num ${t===c.tier?"":"dim"}">${
                  v && v.lift!=null ? v.lift.toFixed(3) : "&mdash;"}</td>`;
              }).join("") + `</tr>`).join("")
        + `</table>`
      : "";

    h += card("How legs move together",
      `<table><thead><tr><th>relationship</th><th class="num">lift</th>
       <th class="num">each half</th>
       <th class="num">pairs</th></tr></thead><tbody>${rows}</tbody></table>`
      + ((c.top_pairs||[]).length
         ? `<div class="note" style="margin-top:10px">Strongest measured stat
            pairs: ` + c.top_pairs.slice(0,4).map(p =>
              `${esc(p.stat_a)}&times;${esc(p.stat_b)} ${p.lift}`).join(", ")
            + `</div>`
         : "")
      + tierTable
      + repTable(c),
      "Lift is P(both hit) / P(a)P(b). Above 1 they clear together more often "
      + "than chance, which <b>raises</b> the joint for an all-must-hit entry. "
      + "Measured from the graded archive, pooled by relationship because "
      + "player-pair lifts do not replicate here (split-half r = 0.027). "
      + `Figures above are for the <b>${esc(c.tier||"")}</b> tier, which is `
      + "what the entry builder bets. <b>Lift is bounded by 1/max(p) so it is "
      + "not comparable across tiers</b> — a 21%-base-rate tier can reach 4.8 "
      + "where a 50% one cannot exceed 2.0, which is why the pooled row (a "
      + "demon number, from two thirds of the archive) is not used here.");
  }

  const slips = d.slips || [];
  h += card("Best entries available",
    slips.length
      ? slips.map(s => {
          const gain = s.ev - s.ev_independent;
          return `<div style="margin-bottom:14px">
          <b>${s.n_legs}-pick</b>
          <span class="pill">${esc(s.shape||"")}</span> ·
          pays ${s.mult?.toFixed(1)}x · joint ${pct(s.joint)} ·
          EV <span class="${s.ev>0?'good':'bad'}">${sgn(s.ev)}</span>
          ${Math.abs(gain) > 0.001
            ? `<span class="note">(${sgn(s.ev_independent)} if the legs were
               independent, ${gain>0?"+":""}${(gain*100).toFixed(1)}pt from
               correlation)</span>` : ""}
          <div class="note">${(s.legs||[]).map(l =>
            `${l.player} ${l.side==="under"?"LESS":"MORE"} ${l.line} ${l.stat}`
          ).join(" · ")}</div>
          ${(s.correlated_pairs||[]).length
            ? `<div class="note dim">correlated: ` + s.correlated_pairs.map(p =>
                `${esc(p.a)}&times;${esc(p.b)} ${p.rel} ${p.lift}`).join(", ")
              + `</div>` : ""}
          ${evBand(s.ev_band)}
        </div>`;
        }).join("")
      : `<div class="empty">nothing priceable on the board</div>`,
    d.slips_note || "");

  root.innerHTML = h;
  sub.textContent = d.scanned_at
    ? `${(d.n_scanned||0).toLocaleString()} legs scanned · `
      + `${d.n_priceable||0} priceable · ${ageTxt(d.age_seconds)} old`
    : "the whole board, priced against the books";
}

async function tick(){
  try{
    render(await (await fetch("/api/recommendations",{cache:"no-store"})).json());
  }catch(e){
    document.getElementById("root").innerHTML =
      `<div class="card"><div class="empty">not reachable</div></div>`;
  }
}
tick(); setInterval(tick, 30000);
