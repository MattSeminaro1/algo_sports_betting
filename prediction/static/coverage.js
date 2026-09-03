// Board coverage, two levels deep: league -> sport, then stat -> market.
//
// A notification cannot carry this, so it lives here. The daily audit links to
// this page rather than trying to summarise a 28-league table into a push.

const esc = s => String(s==null?"":s).replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

let open = null;      // expanded league, kept across refreshes
let filter = "all";   // all | priceable | gaps

function bar(pct, cls){
  return `<span class="bar"><i class="${cls}" style="width:${Math.round(pct*100)}%"></i></span>`;
}

function statusCell(s){
  if(s.status === "priceable")
    return `<span class="good">${esc(s.market_key)}</span>
            <span class="dim"> · ${s.n_books} book${s.n_books===1?"":"s"}</span>`;
  if(s.status === "mapped_no_book")
    // The gap that matters: configured, and nothing quotes it. Looks like
    // coverage on a "mapped" count and produces nothing.
    return `<span class="warn">${esc(s.market_key)}</span>
            <span class="dim"> · no book quotes it</span>`;
  return `<span class="dim">unmapped</span>`;
}

function leagueRow(l, i){
  // Why a league is at 0% matters more than the 0% itself.
  let why = "";
  if(l.sport_key) why = `<span class="dim">${esc(l.sport_key)}</span>`;
  else if(l.period_league) why = `<span class="dim">period prop — books quote the full game</span>`;
  else if(l.rejected_reason) why = `<span class="dim">${esc(l.rejected_reason).slice(0,60)}</span>`;
  else why = `<span class="warn">not configured</span>`;

  const rows = [`<tr class="clickable" data-lg="${i}">
    <td><b>${esc(l.league)}</b><div class="note">${why}</div></td>
    <td class="num">${l.board_rows.toLocaleString()}</td>
    <td class="num">${(l.priceable_pct*100).toFixed(0)}%<br>
        ${bar(l.priceable_pct, l.priceable_pct>0.5?"good":(l.priceable_pct>0?"warn":"bad"))}</td>
    <td class="dim">${l.n_stats} stat${l.n_stats===1?"":"s"} · tap</td></tr>`];

  if(open === i){
    const stats = (l.stats||[]).filter(s =>
      filter === "all" ? true
      : filter === "priceable" ? s.status === "priceable"
      : s.status !== "priceable");
    rows.push(`<tr><td colspan="4" class="detail">
      <table class="mini"><thead><tr>
        <th>PrizePicks stat</th><th class="num">rows</th>
        <th>ParlayAPI market</th></tr></thead><tbody>`
      + (stats.length ? stats.map(s => `<tr>
            <td>${esc(s.stat)}</td>
            <td class="num">${s.rows.toLocaleString()}</td>
            <td>${statusCell(s)}</td></tr>`).join("")
         : `<tr><td colspan="3" class="empty">nothing in this filter</td></tr>`)
      + `</tbody></table></td></tr>`);
  }
  return rows.join("");
}

function render(d){
  const root = document.getElementById("root");
  const sub = document.getElementById("sub");
  if(d.error){ root.innerHTML = `<div class="card bad">${esc(d.error)}</div>`; return; }

  const tot = d.board_rows || 1;
  let h = `<div class="card"><div class="grid">
    <div class="kv"><div class="k">board rows</div>
      <div class="v">${d.board_rows.toLocaleString()}</div></div>
    <div class="kv"><div class="k">leagues</div>
      <div class="v">${d.n_leagues}</div></div>
    <div class="kv"><div class="k">mapped</div>
      <div class="v">${(d.mapped_rows/tot*100).toFixed(1)}%</div></div>
    <div class="kv"><div class="k">priceable</div>
      <div class="v good">${(d.priceable_rows/tot*100).toFixed(1)}%</div></div>
  </div>
  <div class="note">"mapped" means a market key is configured. "priceable"
    means a book actually quotes it two-sided, which is the only kind that can
    be devigged — the difference between them is coverage that looks real and
    produces nothing.</div></div>`;

  h += `<nav class="chips">`
    + ["all","priceable","gaps"].map(f =>
        `<a href="#" data-f="${f}" class="${f===filter?'on':''}">${f}</a>`).join("")
    + `</nav>`;

  h += `<div class="card wrap"><table><thead><tr>
      <th>league → sport</th><th class="num">rows</th>
      <th class="num">priceable</th><th></th></tr></thead><tbody>`
    + (d.leagues||[]).map(leagueRow).join("") + `</tbody></table></div>`;

  root.innerHTML = h;
  root.querySelectorAll("tr.clickable").forEach(tr => {
    tr.onclick = () => { const i = Number(tr.dataset.lg);
                         open = (open === i) ? null : i; render(d); };
  });
  root.querySelectorAll(".chips a").forEach(a => {
    a.onclick = ev => { ev.preventDefault(); filter = a.dataset.f; render(d); };
  });
  sub.textContent = `generated ${(d.generated_at||"").replace("T"," ")}`;
}

async function tick(){
  try{ render(await (await fetch("/api/coverage",{cache:"no-store"})).json()); }
  catch(e){ document.getElementById("sub").textContent = "not reachable"; }
}
tick();
