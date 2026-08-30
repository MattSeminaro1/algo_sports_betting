// Recommendations: best single legs, correlations, and slips worth placing.
//
// Reads /api/recommendations. The scan itself lives server-side because it is
// a whole-board sweep over SQLite -- thousands of legs against the quote store
// -- and shipping that to a phone to compute would be absurd.
//
// Structure only at this point: the endpoint is not built yet, so this renders
// what it can and says plainly what is missing rather than showing an empty
// page that looks broken.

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

  const legs = d.singles || [];
  h += card("Best single legs",
    legs.length
      ? `<table><thead><tr><th>leg</th><th class="num">line</th><th>side</th>
         <th class="num">P</th><th class="num">edge</th><th class="num">books</th>
         <th>age</th></tr></thead><tbody>`
        + legs.map(legRow).join("") + `</tbody></table>`
      : `<div class="empty">nothing clears the bar right now</div>`,
    d.singles_note || "");

  const corr = d.correlations || [];
  h += card("Highest correlations",
    corr.length
      ? `<table><thead><tr><th>pair</th><th class="num">lift</th>
         <th class="num">n</th></tr></thead><tbody>`
        + corr.map(c => `<tr><td>${c.label||""}</td>
            <td class="num">${c.lift==null?"—":sgn(c.lift)}</td>
            <td class="num dim">${c.n ?? "—"}</td></tr>`).join("")
        + `</tbody></table>`
      : `<div class="empty">no pair clears the sample bar</div>`,
    // The finding already recorded in this project: pair-specific lifts do not
    // replicate (split-half r = 0.027), so anything shown here has to be
    // pooled rather than pair-specific or it is noise dressed as an edge.
    d.correlations_note
      || "pooled lifts only — pair-specific lifts measured a split-half r of 0.027");

  const slips = d.slips || [];
  h += card("Recommended slips",
    slips.length
      ? slips.map(s => `<div style="margin-bottom:12px">
          <b>${s.n_legs}-pick</b> · pays ${s.mult?.toFixed(2)}x ·
          EV <span class="${s.ev>0?'good':'bad'}">${sgn(s.ev)}</span>
          <div class="note">${(s.legs||[]).map(l=>l.player).join(" · ")}</div>
        </div>`).join("")
      : `<div class="empty">no slip clears the payout bar</div>`,
    d.slips_note || "");

  root.innerHTML = h;
  sub.textContent = d.scanned_at
    ? `${d.n_scanned||0} legs scanned · ${ageTxt(d.age_seconds)} ago`
    : "the whole board, priced against the stream";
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
