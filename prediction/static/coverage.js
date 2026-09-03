// Board coverage, from both directions.
//
//   By league  -- what of MY board can I price?      league -> stat -> market
//   By sport   -- what do the BOOKS quote that I am not using?
//                                                    sport  -> market -> stat
//
// The second is the one that grows coverage: a market with 9 books and 9,000
// snapshots that nothing maps to is either an opportunity or a prop
// PrizePicks does not offer, and you cannot tell which without seeing it.

const esc = s => String(s==null?"":s).replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

let view = "leagues";   // leagues | sports
let open = null;        // expanded row, kept across re-renders
let filter = "all";
let DATA = null;

function bar(pct, cls){
  return `<span class="bar"><i class="${cls}" style="width:${Math.round(pct*100)}%"></i></span>`;
}
const n = v => (v||0).toLocaleString();

function tabs(){
  return `<nav class="chips" id="views">`
    + [["leagues","By PrizePicks league"], ["sports","By ParlayAPI sport"],
       ["pplist","PrizePicks leagues"], ["apilist","ParlayAPI sports"]]
        .map(([k,l]) => `<a href="#" data-v="${k}" class="${k===view?'on':''}">${l}</a>`)
        .join("") + `</nav>`;
}

function filters(opts){
  return `<nav class="chips" id="filters">`
    + opts.map(([k,l]) => `<a href="#" data-f="${k}" class="${k===filter?'on':''}">${l}</a>`)
        .join("") + `</nav>`;
}

// ---------------------------------------------------------------- leagues

function statusCell(s){
  if(s.status === "priceable")
    return `<span class="good">${esc(s.market_key)}</span>
            <span class="dim"> · ${s.n_books} book${s.n_books===1?"":"s"}</span>`;
  if(s.status === "mapped_no_book")
    return `<span class="warn">${esc(s.market_key)}</span>
            <span class="dim"> · no book quotes it</span>`;
  return `<span class="dim">unmapped</span>`;
}

function leagueRow(l, i){
  let why;
  if(l.sport_key) why = `<span class="dim">→ ${esc(l.sport_key)}</span>`;
  else if(l.period_league) why = `<span class="dim">period prop — books quote the full game</span>`;
  else if(l.rejected_reason) why = `<span class="dim">${esc(l.rejected_reason).slice(0,60)}</span>`;
  else why = `<span class="warn">not configured</span>`;

  const rows = [`<tr class="clickable" data-i="${i}">
    <td><b>${esc(l.league)}</b><div class="note">${why}</div></td>
    <td class="num">${n(l.board_rows)}</td>
    <td class="num">${(l.priceable_pct*100).toFixed(0)}%
        ${bar(l.priceable_pct, l.priceable_pct>0.5?"good":(l.priceable_pct>0?"warn":"bad"))}</td>
    <td class="dim">${l.n_stats} stats</td></tr>`];

  if(open === i){
    const stats = (l.stats||[]).filter(s =>
      filter === "all" ? true
      : filter === "priceable" ? s.status === "priceable"
      : s.status !== "priceable");
    rows.push(`<tr><td colspan="4" class="detail">
      <table class="mini"><thead><tr><th>PrizePicks stat</th>
        <th class="num">rows</th><th>ParlayAPI market</th></tr></thead><tbody>`
      + (stats.length ? stats.map(s => `<tr><td>${esc(s.stat)}</td>
            <td class="num">${n(s.rows)}</td><td>${statusCell(s)}</td></tr>`).join("")
         : `<tr><td colspan="3" class="empty">nothing in this filter</td></tr>`)
      + `</tbody></table></td></tr>`);
  }
  return rows.join("");
}

// ----------------------------------------------------------------- sports

function marketRow(m){
  const who = m.used
    ? m.mapped_from.map(u => `${esc(u.league)} / ${esc(u.stat)}`).join("<br>")
    : `<span class="dim">not mapped</span>`;
  return `<tr>
    <td>${esc(m.market_key)}
        ${m.feed_key && m.feed_key !== m.market_key
            ? `<div class="note">feed: ${esc(m.feed_key)}</div>` : ""}</td>
    <td class="num ${m.n_books>=3?'good':'dim'}">${m.n_books}</td>
    <td class="num dim">${n(m.snapshots)}</td>
    <td class="${m.used?'good':''}">${who}</td></tr>`;
}

function sportRow(s, i){
  const pct = s.market_count ? s.used_markets / s.market_count : 0;
  // Out of season, the feed lists only the few markets books are still
  // quoting -- WNBA drops to 3 game lines -- so 0 mapped is the season, not a
  // broken map. Saying so stops it reading as a fault.
  const off = s.in_season === false
    ? `<div class="note warn">out of season — ${n(s.market_count)} market${
        s.market_count===1?"":"s"} live, so nothing to map right now</div>` : "";
  const rows = [`<tr class="clickable" data-i="${i}">
    <td><b>${esc(s.sport_key)}</b>
        <div class="note">${esc(s.title||"")}${s.leagues.length
          ? ` · ${esc(s.leagues.join(", "))}` : ""}</div>${off}</td>
    <td class="num">${s.used_markets}/${n(s.market_count)}</td>
    <td class="num">${s.in_season === false ? '<span class="dim">—</span>'
        : (pct*100).toFixed(0)+"%"+bar(pct, pct>0.05?"good":"warn")}</td>
    <td class="dim">tap</td></tr>`];

  if(open === i){
    const ms = (s.markets||[]).filter(m =>
      filter === "all" ? true
      : filter === "used" ? m.used
      : (!m.used && m.n_books >= 3));   // "opportunities"
    rows.push(`<tr><td colspan="4" class="detail">
      <table class="mini"><thead><tr><th>ParlayAPI market</th>
        <th class="num">books</th><th class="num">snaps</th>
        <th>PrizePicks stat</th></tr></thead><tbody>`
      + (ms.length ? ms.map(marketRow).join("")
         : `<tr><td colspan="4" class="empty">nothing in this filter</td></tr>`)
      + `</tbody></table>`
      + (s.truncated
          ? `<div class="note">showing the top 120 of ${n(s.market_count)}
             markets; mapped ones are never cut</div>` : "")
      + `</td></tr>`);
  }
  return rows.join("");
}

// -------------------------------------------------------------- catalogues
//
// Plain lists of the two vocabularies. The analysis views only show what is
// configured; these show everything, which is what you want when asking "is
// there even a sport for this" or "what else is on the board".

let q = "";           // free-text filter, shared by both list views
const MARKETS = {};   // sport_key -> its market catalogue, fetched on first tap

async function loadMarkets(key){
  if(MARKETS[key] !== undefined) return;   // already loaded or loading
  MARKETS[key] = undefined;
  try{
    const r = await fetch(`/api/sport_markets?key=${encodeURIComponent(key)}`,
                          {cache:"no-store"});
    MARKETS[key] = await r.json();
  }catch(e){
    MARKETS[key] = {error:"could not load markets", markets:[]};
  }
  if(open === key) render();
}

function searchBox(placeholder){
  return `<div class="card" style="padding:10px"><input id="q" type="search"
    placeholder="${placeholder}" value="${esc(q)}"
    autocomplete="off" autocapitalize="off" spellcheck="false"></div>`;
}

// league name -> its full stat list, taken from the analysis section so a tap
// costs nothing: the same report already carries every stat per league.
function statsForLeague(d, name){
  return (d.leagues || []).find(l => l.league === name)?.stats || [];
}

function ppList(d){
  const rows = (d.catalogue?.leagues || []).filter(l =>
    !q || l.league.toLowerCase().includes(q.toLowerCase()));
  let h = searchBox("filter leagues…")
    + `<div class="card wrap"><table><thead><tr>
        <th>PrizePicks league</th><th class="num">rows</th>
        <th class="num">stats</th><th>ParlayAPI sport</th></tr></thead><tbody>`;
  rows.forEach(l => {
    let right;
    if(l.sport_key) right = `<span class="good">${esc(l.sport_key)}</span>`;
    else if(l.period_league) right = `<span class="dim">period / season prop</span>`;
    else if(l.rejected_reason) right = `<span class="dim">${esc(l.rejected_reason).slice(0,52)}</span>`;
    else right = `<span class="warn">not configured</span>`;
    // "no rows today" is a season, not a fault. Distinguishing it from
    // "unconfigured" is the whole point of listing these.
    const off = !l.on_board
      ? ` <span class="dim">· nothing on the board today</span>` : "";
    h += `<tr class="clickable" data-pp="${esc(l.league)}">
        <td><b>${esc(l.league)}</b>${off}</td>
        <td class="num">${l.on_board ? n(l.board_rows) : "—"}</td>
        <td class="num dim">${l.on_board ? l.n_stats : "—"}</td>
        <td>${right}</td></tr>`;
    if(open === l.league){
      const stats = statsForLeague(d, l.league);
      h += `<tr><td colspan="4" class="detail">
        <table class="mini"><thead><tr><th>PrizePicks market</th>
          <th class="num">rows</th><th class="num">players</th>
          <th>ParlayAPI market</th></tr></thead><tbody>`
        + stats.map(s => `<tr><td>${esc(s.stat)}</td>
            <td class="num">${n(s.rows)}</td>
            <td class="num dim">${n(s.players)}</td>
            <td>${statusCell(s)}</td></tr>`).join("")
        + `</tbody></table></td></tr>`;
    }
  });
  return h + `</tbody></table></div>`
    + `<div class="note">${rows.length} of ${d.catalogue?.leagues?.length||0}
       leagues on the board. Tap one for every market it posts.</div>`;
}

function apiList(d){
  const all = d.catalogue?.sports || [];
  const rows = all.filter(s => {
    if(filter === "configured" && !s.configured) return false;
    if(!q) return true;
    const t = q.toLowerCase();
    return (s.key||"").toLowerCase().includes(t)
        || (s.title||"").toLowerCase().includes(t)
        || (s.group||"").toLowerCase().includes(t);
  });
  // Grouped, because 343 flat rows is a scroll, not a list.
  const byGroup = {};
  rows.forEach(s => (byGroup[s.group || "other"] ||= []).push(s));

  let h = filters([["all","all"],["configured","configured only"]])
        + searchBox("filter sports — try 'tennis', 'soccer_epl'…");
  for(const g of Object.keys(byGroup).sort()){
    h += `<div class="card wrap"><div class="k" style="margin-bottom:8px">
          ${esc(g)} <span class="dim">· ${byGroup[g].length}</span></div>
          <table><tbody>`;
    byGroup[g].forEach(s => {
      h += `<tr class="clickable" data-sk="${esc(s.key)}">
          <td>${s.configured ? "<b>"+esc(s.key)+"</b>" : esc(s.key)}
              ${s.configured ? ' <span class="good">· configured</span>' : ""}</td>
          <td class="dim">${esc(s.title||"")}</td>
          <td class="dim">${s.active === false ? "inactive" : "tap"}</td></tr>`;
      if(open === s.key){
        const m = MARKETS[s.key];
        h += `<tr><td colspan="3" class="detail">`
          + (m === undefined ? `<div class="empty">loading markets…</div>`
             : m.error ? `<div class="empty bad">${esc(m.error)}</div>`
             : !m.markets.length ? `<div class="empty">no markets</div>`
             : `<table class="mini"><thead><tr><th>market</th>
                  <th class="num">books</th><th class="num">snaps</th>
                  </tr></thead><tbody>`
                + m.markets.slice(0,150).map(x => `<tr>
                    <td>${esc(x.market_key)}${
                      x.canonical && x.canonical !== x.feed_key
                        ? `<div class="note">feed: ${esc(x.feed_key)}</div>` : ""}</td>
                    <td class="num ${x.n_books>=3?'good':'dim'}">${x.n_books}</td>
                    <td class="num dim">${n(x.snapshots)}</td></tr>`).join("")
                + `</tbody></table>`
                + (m.market_count > 150
                    ? `<div class="note">showing 150 of ${n(m.market_count)}</div>` : ""))
          + `</td></tr>`;
      }
    });
    h += `</tbody></table></div>`;
  }
  return h + `<div class="note">${rows.length} of ${all.length} sports the
    feed carries. Tap one to load its markets live. Only four are configured —
    the rest are unexplored, though most have no player props.</div>`;
}

// ------------------------------------------------------------------ render

function render(){
  const d = DATA;
  const root = document.getElementById("root");
  const sub = document.getElementById("sub");
  if(!d) return;
  if(d.error){ root.innerHTML = `<div class="card bad">${esc(d.error)}</div>`; return; }

  const tot = d.board_rows || 1;
  let h = `<div class="card"><div class="grid">
    <div class="kv"><div class="k">board rows</div><div class="v">${n(d.board_rows)}</div></div>
    <div class="kv"><div class="k">leagues</div><div class="v">${d.n_leagues}</div></div>
    <div class="kv"><div class="k">mapped</div>
      <div class="v">${(d.mapped_rows/tot*100).toFixed(1)}%</div></div>
    <div class="kv"><div class="k">priceable</div>
      <div class="v good">${(d.priceable_rows/tot*100).toFixed(1)}%</div></div>
  </div>
  <div class="note">"mapped" means a market key is configured. "priceable"
    means a book actually quotes it two-sided, which is the only kind that can
    be devigged — the difference is coverage that looks real and produces
    nothing.</div></div>` + tabs();

  if(view === "leagues"){
    h += filters([["all","all"],["priceable","priceable"],["gaps","gaps"]]);
    h += `<div class="card wrap"><table><thead><tr>
        <th>league → sport</th><th class="num">rows</th>
        <th class="num">priceable</th><th></th></tr></thead><tbody>`
      + (d.leagues||[]).map(leagueRow).join("") + `</tbody></table></div>`;
  } else if(view === "sports"){
    h += filters([["all","all"],["used","mapped"],["gaps","unused, 3+ books"]]);
    h += `<div class="card wrap"><table><thead><tr>
        <th>sport</th><th class="num">markets used</th>
        <th class="num"></th><th></th></tr></thead><tbody>`
      + (d.sports||[]).map(sportRow).join("") + `</tbody></table></div>`;
    h += `<div class="note">Only sports with a configured league are listed —
          those are the ones whose markets were fetched.</div>`;
  } else if(view === "pplist"){
    h += ppList(d);
  } else {
    h += apiList(d);
  }

  root.innerHTML = h;
  root.querySelectorAll("tr.clickable").forEach(tr => {
    tr.onclick = () => {
      // The analysis views key on row index; the catalogue views key on the
      // league or sport name, because their rows are filtered and grouped and
      // an index would point at a different row after a search.
      if(tr.dataset.pp !== undefined){
        open = (open === tr.dataset.pp) ? null : tr.dataset.pp;
      } else if(tr.dataset.sk !== undefined){
        const k = tr.dataset.sk;
        open = (open === k) ? null : k;
        if(open === k) loadMarkets(k);
      } else {
        const i = Number(tr.dataset.i);
        open = (open === i) ? null : i;
      }
      render();
    };
  });
  document.getElementById("views").querySelectorAll("a").forEach(a => {
    a.onclick = ev => { ev.preventDefault(); view = a.dataset.v;
                        open = null; filter = "all"; q = ""; render(); };
  });
  const f = document.getElementById("filters");
  if(f) f.querySelectorAll("a").forEach(a => {
    a.onclick = ev => { ev.preventDefault(); filter = a.dataset.f; render(); };
  });
  const box = document.getElementById("q");
  if(box){
    // Re-render on input loses focus, so it is restored and the caret put back
    // at the end -- otherwise typing a second character is impossible.
    box.oninput = () => { q = box.value; render();
                          const b = document.getElementById("q");
                          if(b){ b.focus();
                                 b.setSelectionRange(b.value.length, b.value.length); } };
  }
  sub.textContent = `generated ${(d.generated_at||"").replace("T"," ")}`;
}

async function tick(){
  try{
    DATA = await (await fetch("/api/coverage",{cache:"no-store"})).json();
    render();
  }catch(e){ document.getElementById("sub").textContent = "not reachable"; }
}
tick();
