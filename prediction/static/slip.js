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
  // The snapshot's age only matters for legs the stream is NOT covering.
  const lv=d.live||{};
  const streaming=(lv.sports||[]).filter(s=>s.connected);
  if(streaming.length){
    h += `<div class="banner" style="border-left-color:var(--good)">
      <b>streaming live</b> — ${streaming.map(s=>s.sport).join(", ")} ·
      ${lv.quotes||0} quotes on ${lv.players_tracked||0} players, free.
      Legs priced from the stream say so in their note.</div>`;
  } else if((lv.sports||[]).length){
    h += `<div class="banner">connecting to the live stream
      (${(lv.sports||[]).map(s=>s.sport).join(", ")})…</div>`;
  }
  if(d.stale && !streaming.length)
    h += `<div class="banner"><b>Book quotes are ${d.book_age_min} min old.</b>
     Pre-game prices do not describe a game already under way.</div>`;
  (d.warnings||[]).forEach(w=>{h+=`<div class="banner">${w}</div>`});
  if(d.combo) h += `<div class="banner">Sides not readable from the page — showing the
     <b>best</b> of ${1<<d.n_legs} combinations. Reload the extension for the real one.</div>`;

  const e=d.entry;
  // Only ONE verdict is ever shown. A fresh fetch supersedes the snapshot
  // entirely -- showing both meant two cards with the same labels and
  // different numbers, and no indication which one to act on.
  if(freshVerdict){
    h += `<div class="card"><div class="note dim">superseded by the fresh
      fetch below — that is the number to read</div></div>`;
  } else if(e){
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
    const key=`${l.player}|${l.stat}|${l.line}`;
    h+=`<tr class="leg" data-key="${encodeURIComponent(key)}">
        <td><b>${l.player}</b></td><td>${l.stat}</td>
        <td class="num">${l.line}</td>${cell("over")}${cell("under")}
        <td class="num">${push?pct(push):"—"}</td>
        <td class="num dim">${bar?pct(bar):"—"}</td>
        <td class="note">${note}</td></tr>
        <tr class="detail" id="d-${i}" style="display:none"><td colspan="8"
          id="dc-${i}"><span class="dim">loading…</span></td></tr>`;
  });
  h+=`</tbody></table><div class="note" style="margin-top:8px">
     Click a leg for the full picture. Percentages are conditional on a decision
     being reached (pushes removed). Green clears the per-leg bar for this entry
     size; a push demotes the entry one size rather than refunding.</div></div>`;
  root.innerHTML=h;
  root.querySelectorAll("tr.leg").forEach((tr,i)=>{
    tr.onclick=()=>toggle(i, decodeURIComponent(tr.dataset.key));
  });
  // keep an expanded row open across the 1s refresh
  if(openLeg!=null && openHtml){
    const c=document.getElementById("dc-"+openLeg);
    if(c){ c.innerHTML=openHtml; document.getElementById("d-"+openLeg).style.display=""; }
  }
  // Preflight only when the SLIP changes. It was on the 1s render loop, which
  // re-asked every second for a slip that had not moved -- and each ask walked
  // the matched file per leg.
  //
  // The signature deliberately EXCLUDES the line. Live lines tick constantly --
  // one leg went 27.5 -> 28.5 -> 29.5 within minutes -- so keying on the line
  // meant the slip "changed" every few seconds and the fetched result was wiped
  // almost as soon as it appeared. Which players and stats are on the slip is
  // what decides whether a previous fetch still describes it.
  const sig=(d.legs||[]).map(l=>`${l.player}~${l.stat}`).join("|");
  const lineSig=(d.legs||[]).map(l=>`${l.line}`).join("|");
  if(sig!==preflightSig){
    preflightSig=sig;
    // different legs entirely, so a previous fetch is about something else
    if(!busy){
      refreshOut=null; freshVerdict=false;
      document.getElementById("rfo").innerHTML="";
    }
    updatePreflight();
  } else if(refreshOut && lineSig!==refreshLineSig && refreshLineSig!=null){
    // same legs, moved lines: keep the numbers but say they have drifted
    const n=document.getElementById("rfmoved");
    if(n) n.innerHTML=`<span class="warn">the line moved since this fetch `
      +`(now ${lineSig.split("|").join(", ")}) — refetch to reprice</span>`;
  }
}

// --- fresh book prices for the whole slip -------------------------------
let refreshOut=null, busy=false, preflightSig=null, lastPreflight=null;
let refreshLineSig=null;
// true once a fetch has produced a verdict, so the snapshot card stands down
let freshVerdict=false;

function applyPreflight(p){
  const s=document.getElementById("rfs"), b=document.getElementById("rfb");
  if(!s||!b) return;
  if(!p.key_present){
    b.disabled=true; s.innerHTML=` · <span class="bad">${p.why}</span>`; return;
  }
  if(!p.ready){
    b.disabled=true;
    const bad=(p.legs||[]).filter(l=>!l.ready).map(l=>`${l.player}: ${l.why}`);
    s.innerHTML=` · <span class="warn">nothing refreshable${bad.length?" — "+bad.join("; "):""}</span>`;
    return;
  }
  b.disabled=false;
  const bad=(p.legs||[]).filter(l=>!l.ready);
  s.innerHTML=` · ${p.credits} credits — ${p.leagues.length} league(s) × `
    + `${p.books.length} books, one pull per league. Each pull is a whole `
    + `sport's props, so it takes a few seconds.`
    + (bad.length?`<div class="note warn">skipping ${bad.length} leg(s): `
        + bad.map(l=>`${l.player} — ${l.why}`).join("; ")+`</div>`:"")
    + (p.early_warning?`<div class="note warn">${p.early_warning}</div>`:"");
}

async function updatePreflight(){
  if(busy) return;
  const s=document.getElementById("rfs"), b=document.getElementById("rfb");
  if(!s||!b) return;
  try{
    const p=await (await fetch("/api/preflight")).json();
    lastPreflight=p;
    applyPreflight(p);
  }catch(e){ s.textContent=" · preflight unavailable"; }
}

async function refreshAll(){
  const s=document.getElementById("rfs"), b=document.getElementById("rfb");
  if(busy) return;
  // Spending is deliberate: confirm the cost before the call, so a stray click
  // cannot quietly consume credits.
  const cost=lastPreflight? lastPreflight.credits : "?";
  if(!confirm(`Fetch fresh book prices?\n\nThis spends ${cost} ParlayAPI `
             +`credits (3 per book per league).`)) return;
  busy=true; b.disabled=true;
  s.innerHTML=' · <b>fetching from books…</b>';
  document.getElementById("rfo").innerHTML="";
  try{
    const r=await fetch("/api/refresh_all",{method:"POST"});
    if(!r.ok){
      s.innerHTML=` · <span class="bad">HTTP ${r.status} from the server</span>`;
      busy=false; b.disabled=false; return;
    }
    const d=await r.json();
    if(d.error){
      s.innerHTML=` · <span class="bad">${d.error}</span>`;
      busy=false; b.disabled=false; return;
    }
    s.innerHTML=` · spent ${d.credits_spent} credits`
      + (d.quota_remaining!=null?`, <b>${d.quota_remaining}</b> left`:"")
      + ` · ${d.rows} rows · ${new Date().toLocaleTimeString()}`;
    let h="";
    // ---- verdict from the prices just fetched ----
    if(d.entry){
      const e=d.entry, good=e.ev>0;
      const cls=d.verdict==="PLACE"?"good":(d.verdict==="PASS"?"bad":"warn");
      const evTxt = (e.ev_low!=null && e.ev_low!==e.ev)
        ? `${sgn(e.ev_low)} … ${sgn(e.ev)}` : sgn(e.ev);
      h+=`<div class="card" style="margin-top:12px"><div class="grid">
        <div class="kv"><div class="k">verdict (fresh)</div>
          <div class="verdict ${cls}">${d.verdict}</div></div>
        <div class="kv"><div class="k">EV</div>
          <div class="ev ${cls}">${evTxt}</div></div>
        <div class="kv"><div class="k">P(all hit)</div><div class="v">${pct(e.joint)}</div></div>
        <div class="kv"><div class="k">breakeven</div>
          <div class="v">${e.breakeven?e.breakeven.toFixed(2)+"×":"—"}</div></div>
        <div class="kv"><div class="k">pays</div>
          <div class="v">${e.mult.toFixed(2)}×</div></div>
        <div class="kv"><div class="k">per-leg bar</div>
          <div class="v">${pct(e.per_leg_bar)}</div></div>
      </div>`;
      h+=`<div class="note">${e.mult_source}`
       + (e.push_any>0?` · P(any push) ${pct(e.push_any)}`:"")
       + (d.freshest_quote_s!=null?` · freshest quote ${d.freshest_quote_s<90
            ?d.freshest_quote_s.toFixed(0)+"s":(d.freshest_quote_s/60).toFixed(0)+"m"}`:"")
       + `</div>`;
      if(!d.sides_known)
        h+=`<div class="note warn">${d.verdict_why} — sides shown as `
          +`<b>${(e.combo||[]).map(s=>s==="over"?"MORE":"LESS").join(" / ")}</b></div>`;
      if(d.bounded_why)
        h+=`<div class="note warn">${d.bounded_why}</div>`;
      if(d.stale_warning)
        h+=`<div class="note bad">${d.stale_warning}</div>`;
      h+=`</div>`;
    } else if(d.verdict_why){
      h+=`<div class="card" style="margin-top:12px"><span class="bad"
          style="font-weight:600">NO VERDICT</span>
          <div class="note">${d.verdict_why}</div></div>`;
    }

    d.legs.forEach(l=>{
      const dec=l.decomposition||{};
      h+=`<div style="margin-top:14px"><b>${l.player}</b> · ${l.stat} ${l.line}
          <span class="note">${l.league||""} · ${l.n_book_rows||0} book quotes`
        + (l.live?` · <b class="warn">IN PLAY</b>`:"")+`</span>`;
      // Staleness is stated once, in the verdict card. Repeating the same
      // paragraph under every leg buried the numbers it was warning about --
      // the age column already carries it per quote, colour-coded.
      if(dec.over_bounds&&!dec.over){
        const ob=dec.over_bounds, ub=dec.under_bounds;
        const src = ob.one_sided
          ? `only book line(s) ${ob.from.join(", ")} — one-sided constraint`
          : `bounded by book lines ${ob.from.join(" and ")}`;
        h+=`<table class="mini"><tr><th>PrizePicks ${l.line}</th><th></th><th></th></tr>
            <tr><td>MORE</td><td><b>${pct(ob.low)}–${pct(ob.high)}</b></td>
              <td class="dim">${src}</td></tr>
            <tr><td>LESS</td><td><b>${pct(ub.low)}–${pct(ub.high)}</b></td>
              <td class="dim">no book at ${l.line} exactly</td></tr></table>`;
      }
      if(dec.over||dec.under){
        h+=`<table class="mini"><tr><th>PrizePicks ${l.line}</th><th></th><th></th></tr>`;
        if(dec.over)  h+=`<tr><td>MORE</td><td><b>${pct(dec.over.prob)}</b></td>
            <td class="dim">from book line ${dec.over.from_line}, ${dec.over.n_books} book(s)</td></tr>`;
        if(dec.push)  h+=`<tr><td>PUSH</td><td><b>${pct(dec.push.prob)}</b></td>
            <td class="dim">exact, from the straddling rungs</td></tr>`;
        if(dec.under) h+=`<tr><td>LESS</td><td><b>${pct(dec.under.prob)}</b></td>
            <td class="dim">from book line ${dec.under.from_line}, ${dec.under.n_books} book(s)</td></tr>`;
        h+=`</table>`;
      }
      if(!(l.quotes||[]).length){
        h+=`<div class="note warn">${l.why||"no book quoted this player/market"}</div></div>`;
        return;
      }
      // per-book detail: which book posted what, and how far each sits from
      // its peers -- a lone book against two others is usually a broken quote
      h+=`<table class="mini"><tr><th>line</th><th>book</th><th>over</th>
          <th>under</th><th>P(over)</th><th>vs median</th><th>age</th></tr>`;
      (l.quotes||[]).forEach(q=>{
        const disp = q.dispersion!=null
          ? ` <span class="${q.dispersion>0.03?'warn':'dim'}">±${(q.dispersion*100).toFixed(1)}c</span>` : "";
        h+=`<tr><td rowspan="${q.books.length}"><b>${q.book_line}</b>${disp}</td>`
         + bookRows(q);
      });
      h+=`</table></div>`;
    });
    if(d.errors&&d.errors.length) h+=`<div class="note bad">${d.errors.join("<br>")}</div>`;
    h+=`<div class="note">Live book prices, fetched just now. The leg table
        further down still shows the last daily match until it re-runs.</div>`;
    h=`<div class="note" id="rfmoved"></div>`+h;
    refreshOut=h;
    freshVerdict=!!d.entry;
    refreshLineSig=(d.legs||[]).map(l=>`${l.line}`).join("|");
    document.getElementById("rfo").innerHTML=h;
  }catch(e){
    // A thrown exception used to leave a blank panel, which read as "nothing
    // happened" when the fetch had in fact succeeded.
    s.innerHTML=` · <span class="bad">refresh failed: ${e}</span>`;
    document.getElementById("rfo").innerHTML=
      `<div class="note bad">the fetch returned but could not be rendered: `
      +`${e}. The data is at /api/refresh_all.</div>`;
  }
  busy=false; b.disabled=false;
}

let openLeg=null, openHtml=null;
async function toggle(i,key){
  const row=document.getElementById("d-"+i);
  if(openLeg===i){ row.style.display="none"; openLeg=null; openHtml=null; return; }
  if(openLeg!=null){ const p=document.getElementById("d-"+openLeg); if(p) p.style.display="none"; }
  openLeg=i; row.style.display="";
  const [player,stat,line]=key.split("|");
  const c=document.getElementById("dc-"+i);
  c.innerHTML='<span class="dim">analysing…</span>';
  const q=`player=${encodeURIComponent(player)}&stat=${encodeURIComponent(stat)}&line=${line}`;
  try{
    const d=await (await fetch("/api/detail?"+q)).json();
    openHtml=detailHtml(d,q,i); c.innerHTML=openHtml;
  }catch(e){ c.innerHTML='<span class="bad">detail failed</span>'; }
}

function detailHtml(d,q,i){
  if(d.error) return `<span class="bad">${d.error}</span>`;
  let h="";
  const dec=d.decomposition||{};
  h+=`<b>${d.player} — ${d.stat} ${d.line}</b>`
   + (d.league?` <span class="dim">· ${d.league}</span>`:"")+`<br>`;

  if(d.rungs&&d.rungs.length){
    h+=`<table class="mini"><tr><th>book line</th><th>P(over)</th><th>books</th>
        <th>dispersion</th><th>who</th></tr>`;
    d.rungs.forEach(r=>{
      const disp = r.dispersion!=null
        ? `<span class="${r.dispersion>0.03?'warn':''}">${(r.dispersion*100).toFixed(1)}c</span>`
        : '<span class="dim">—</span>';
      const who = (r.books&&r.books.length) ? r.books.join(", ")
        : '<span class="dim">—</span>';
      h+=`<tr><td>${r.book_line}</td><td>${pct(r.p_over)}</td>
          <td>${r.n_books}${r.one_sided?' <span class="warn">1-sided</span>':''}</td>
          <td>${disp}</td><td class="dim">${who}</td></tr>`;
    });
    h+=`</table><div class="note">snapshot from the last match. Dispersion over
        3c is flagged: books that far apart are not agreeing on a price.</div>`;
  } else h+=`<span class="dim">no book prices this player/stat</span><br>`;

  // What each book is posting, not just the median of them. The snapshot above
  // names its books but cannot show their odds -- the matcher medians them away
  // before writing the row -- so these come live off the stream, free.
  if(d.live_books&&d.live_books.length){
    h+=`<div style="margin-top:10px"><b>Odds by book</b>
        <span class="note">· live stream, no credits</span>
        <table class="mini"><tr><th>line</th><th>book</th><th>over</th>
        <th>under</th><th>P(over)</th><th>vs median</th><th>age</th></tr>`;
    d.live_books.forEach(q=>{
      const disp = q.dispersion!=null
        ? ` <span class="${q.dispersion>0.03?'warn':'dim'}">±${(q.dispersion*100).toFixed(1)}c</span>` : "";
      h+=`<tr><td rowspan="${q.books.length}"><b>${q.book_line}</b>${disp}</td>`
       + bookRows(q);
    });
    h+=`</table></div>`;
  } else if(d.rungs&&d.rungs.length){
    h+=`<div class="note">no live quote for this player right now, so the
        snapshot's book names above come without their odds — the match stores
        the median, not the individual prices.</div>`;
  }

  if(dec.over||dec.under){
    h+=`<div style="margin-top:10px"><b>Exact decomposition of ${d.line}</b><table class="mini">`;
    if(dec.over)  h+=`<tr><td>MORE</td><td>${pct(dec.over.prob)}</td>
                      <td class="dim">from book ${dec.over.from_line}</td></tr>`;
    if(dec.push)  h+=`<tr><td>PUSH</td><td>${pct(dec.push.prob)}</td>
                      <td class="dim">exact, from rungs ${dec.push.from_line}</td></tr>`;
    if(dec.under) h+=`<tr><td>LESS</td><td>${pct(dec.under.prob)}</td>
                      <td class="dim">from book ${dec.under.from_line}</td></tr>`;
    h+=`</table></div>`;
  }

  const k=d.kalshi;
  if(k){
    h+=`<div style="margin-top:10px"><b>Kalshi</b>
        <span class="note">· free exchange price, no credits</span>`;
    if(!k.covered){
      h+=`<div class="note">${k.why||"no market"}</div>`;
    } else {
      const dq=k.decomposition||{};
      if(dq.over||dq.under){
        h+=`<table class="mini">`;
        if(dq.over)  h+=`<tr><td>MORE</td><td>${pct(dq.over.prob)}</td>
                         <td class="dim">from ${dq.over.from_line}</td></tr>`;
        if(dq.push)  h+=`<tr><td>PUSH</td><td>${pct(dq.push.prob)}</td>
                         <td class="dim">exact</td></tr>`;
        if(dq.under) h+=`<tr><td>LESS</td><td>${pct(dq.under.prob)}</td>
                         <td class="dim">from ${dq.under.from_line}</td></tr>`;
        h+=`</table>`;
      } else if(k.why){ h+=`<div class="note">${k.why}</div>`; }
      if(k.quotes&&k.quotes.length){
        h+=`<table class="mini"><tr><th>line</th><th>mid</th><th>spread</th>
            <th>vol</th><th></th></tr>`
         + k.quotes.map(q=>`<tr><td>${q.line}</td><td>${pct(q.mid)}</td>
            <td>${q.spread_c.toFixed(0)}c</td><td>${q.volume.toFixed(0)}</td>
            <td class="${q.extreme?'warn':'dim'}">${q.extreme?"effectively decided":""}</td></tr>`).join("")
         + `</table>`;
      }
    }
    h+=`</div>`;
  }

  if(d.form){
    h+=`<div style="margin-top:10px"><b>Own games</b><table class="mini">
        <tr><th>window</th><th>n</th><th>over</th><th>push</th><th>under</th><th>median</th></tr>`;
    d.form.forEach(f=>{h+=`<tr><td>${f.window}</td><td>${f.n}</td>
      <td>${pct(f.over)}</td><td>${pct(f.push)}</td><td>${pct(f.under)}</td>
      <td>${f.median}</td></tr>`});
    h+=`</table>`;
    if(d.recent){
      const mx=Math.max(...d.recent,d.line);
      h+=`<div class="bars">`+d.recent.map(v=>
        `<i class="${v>d.line?'hit':''}" style="height:${Math.max(2,v/mx*34)}px"
            title="${v}"></i>`).join("")+`</div>
          <div class="note">last ${d.recent.length} games · solid = over ${d.line}</div>`;
    }
    if(d.book_vs_recent!=null){
      const gap=Math.abs(d.book_vs_recent);
      h+=`<div class="note" style="margin-top:6px">book vs ${d.compared_to||"recent"}:
        <b class="${gap>0.15?'warn':''}">${sgn(d.book_vs_recent)}</b>
        ${gap>0.15?" — they disagree. One is stale: either form has moved since the season sample, or the book knows something about tonight (matchup, minutes, injury). Check before trusting either.":" — consistent"}</div>`;
    }
    h+=`</div>`;
  } else h+=`<div class="note" style="margin-top:8px">no game log available for this player/stat</div>`;

  h+=`<div style="margin-top:12px">
      <button class="spend" onclick="doRefresh(${i},'${q}','${d.league||""}')">
        Fetch fresh book prices (spends credits)</button>
      <span class="note" id="r-${i}"> · uses ParlayAPI: 3 credits per book</span></div>`;
  return h;
}

async function doRefresh(i,q,league){
  const s=document.getElementById("r-"+i);
  s.textContent=" · fetching…";
  try{
    const d=await (await fetch(`/api/refresh?${q}&league=${encodeURIComponent(league)}`,
                               {method:"POST"})).json();
    if(d.error){ s.innerHTML=` · <span class="bad">${d.error}</span>`; return; }
    let t=` · spent ${d.credits_spent} credits`
        + (d.quota_remaining!=null?`, ${d.quota_remaining} left`:"")
        + ` · ${d.rows} rows from ${d.books.join(", ")}`;
    if(d.quotes&&d.quotes.length){
      t+=`<table class="mini"><tr><th>line</th><th>P(over)</th></tr>`
       + d.quotes.map(x=>`<tr><td>${x.book_line}</td><td>${pct(x.p_over)}</td></tr>`).join("")
       + `</table>`;
    } else t+=` · <span class="warn">no quotes returned for this player/market</span>`;
    if(d.errors&&d.errors.length) t+=`<div class="note bad">${d.errors.join("<br>")}</div>`;
    s.innerHTML=t;
    openHtml=document.getElementById("dc-"+i).innerHTML;
  }catch(e){ s.innerHTML=' · <span class="bad">refresh failed</span>'; }
}
async function tick(){
  try{ render(await (await fetch("/api/slip",{cache:"no-store"})).json()); }
  catch(e){ document.getElementById("sub").textContent="bridge/UI not reachable"; }
}

tick(); setInterval(tick, 1000);
