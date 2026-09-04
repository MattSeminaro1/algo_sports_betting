// Health: is the pipeline running, working, and growing.
//
// Three questions in that order, because they fail in that order and each one
// is invisible from the layer above it:
//
//   RUNNING  a job that silently stopped. Nothing errors; the archive just
//            quietly stops growing and you notice a fortnight later.
//   WORKING  failures, and runs killed mid-flight. An orphan run is a process
//            that never got far enough to fail, so nothing was logged and no
//            output went missing -- the started-never-finished row is the
//            only trace it existed.
//   GROWING  row counts and freshness. A job can run, exit 0, and write
//            nothing. snapshot_lines does exactly that if it ever drifts past
//            first pitch. Only the data disproves a green tick.
//
// ASCII punctuation only; see analytics.js for why.

// A job is late when its last run is older than this. Generous: these are
// daily jobs, so a late start or a manual re-run should not light up red.
const STALE_H = 30;

function esc(s){
  return String(s==null?"":s).replace(/[&<>"']/g, c => ({
    "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
  }[c]));
}
function card(title, inner, note){
  return `<div class="card"><div class="k" style="margin-bottom:10px">${title}</div>`
       + inner + (note ? `<div class="note">${note}</div>` : "") + `</div>`;
}
const hrs = h => h==null ? "-"
  : (h < 1 ? Math.round(h*60)+"m" : (h < 48 ? h.toFixed(1)+"h" : (h/24).toFixed(1)+"d"));
const secs = s => s==null ? "-" : (s < 1 ? (s*1000).toFixed(0)+"ms" : s.toFixed(1)+"s");
const num = n => n==null ? "-" : n.toLocaleString();

function jobRow(j){
  const late = j.age_h != null && j.age_h > STALE_H;
  const bad  = j.failures > 0 || j.orphans > 0;
  const cls  = j.last_status === "failed" ? "bad" : (late || bad ? "warn" : "good");
  const state = j.last_status === "failed" ? "FAILED"
              : (late ? "LATE" : (j.orphans ? "ORPHAN" : "ok"));
  return `<tr>
    <td><b>${esc(j.job)}</b>${j.last_error
        ? `<div class="note bad">${esc(j.last_error)}</div>` : ""}</td>
    <td class="${cls}">${state}</td>
    <td class="num">${hrs(j.age_h)}</td>
    <td class="num dim">${j.runs}</td>
    <td class="num ${j.failures?'bad':'dim'}">${j.failures}</td>
    <td class="num">${secs(j.p50_s)}</td>
    <td class="num dim">${secs(j.max_s)}</td>
  </tr>`;
}

function render(d){
  const root = document.getElementById("root");
  if(d.error){
    root.innerHTML = card("Not available", `<div class="empty">${esc(d.error)}</div>`);
    return;
  }
  let h = "";

  // --- freshness first: the inputs everything else derives from ---
  const f = d.freshness || {};
  const boardCls = f.board_fresh ? "good" : "bad";
  h += card("Freshness", `<div class="grid">
      <div class="kv"><div class="k">board</div>
        <div class="v ${boardCls}">${hrs(f.board_age_h)}</div>
        <div class="note">${f.board_fresh ? "fresh" : "STALE - the scrape did not refresh it"}</div></div>
      <div class="kv"><div class="k">outcomes</div>
        <div class="v">${hrs(f.outcomes_age_h)}</div>
        <div class="note">last graded value</div></div>
      <div class="kv"><div class="k">closing lines</div>
        <div class="v">${hrs(f.closing_age_h)}</div>
        <div class="note">unrecoverable if missed</div></div>
    </div>`,
    "A missed closing-line day cannot be recovered: the pre-game consensus is "
    + "gone once the game starts and matched_latest.jsonl is overwritten.");

  // --- jobs ---
  const jobs = d.jobs || [];
  h += card("Jobs (14 days)",
    jobs.length
      ? `<div class="wrap"><table><thead><tr>
          <th>job</th><th>state</th><th class="num">last</th>
          <th class="num">runs</th><th class="num">fails</th>
          <th class="num">p50</th><th class="num">max</th>
         </tr></thead><tbody>${jobs.map(jobRow).join("")}</tbody></table></div>`
      : `<div class="empty">nothing has run yet</div>`,
    "p50 and max rather than a mean: one retrying scrape drags an average "
    + "somewhere no individual run has ever been.");

  // --- orphans: the failure nothing else can see ---
  const orph = d.orphans || [];
  if(orph.length){
    h += card("Killed mid-run",
      `<table><tbody>${orph.map(o =>
        `<tr><td><b>${esc(o.job)}</b><div class="note">${esc(o.host||"")}</div></td>
         <td class="num warn">${hrs((Date.now()/1000 - o.started_ts)/3600)}</td></tr>`
      ).join("")}</tbody></table>`,
      "Started and never reported an end. Usually the machine slept or "
      + "rebooted. Check Power settings: sleep should be Never.");
  }

  // --- recent failures ---
  const fails = d.failures || [];
  if(fails.length){
    h += card("Recent failures",
      `<table><tbody>${fails.map(r =>
        `<tr><td><b>${esc(r.job)}</b>
          <div class="note bad">${esc(r.error||"")}</div></td>
         <td class="num dim">${hrs((Date.now()/1000 - r.started_ts)/3600)}</td></tr>`
      ).join("")}</tbody></table>`);
  }

  // --- is it growing ---
  const g = d.data || {};
  const cells = [
    ["graded legs", g.graded_legs], ["board rows", g.board_rows],
    ["outcomes", g.outcomes], ["closing lines", g.closing_lines],
    ["games", g.games], ["players", g.players], ["quotes", g.quotes],
  ].map(([k,v]) => `<div class="kv"><div class="k">${k}</div>
      <div class="v">${num(v)}</div></div>`).join("");
  h += card("Archive", `<div class="grid">${cells}
      <div class="kv"><div class="k">db</div><div class="v">${g.db_mb ?? "-"} MB</div></div>
      <div class="kv"><div class="k">event log</div><div class="v">${g.events_mb ?? "-"} MB</div></div>
      <div class="kv"><div class="k">id conflicts</div>
        <div class="v ${g.identity_conflicts?'warn':''}">${num(g.identity_conflicts)}</div>
        <div class="note">refused rather than guessed</div></div>
    </div>`,
    `host ${esc(d.host||"?")}`);

  root.innerHTML = h;

  const late = jobs.filter(j => j.age_h != null && j.age_h > STALE_H).length;
  const bad = jobs.filter(j => j.last_status === "failed").length;
  document.getElementById("sub").textContent =
    bad ? `${bad} job(s) failing`
        : (late ? `${late} job(s) late`
                : (f.board_fresh ? "all green" : "board is stale"));
}

async function tick(){
  try{
    render(await (await fetch("/api/health",{cache:"no-store"})).json());
  }catch(e){
    document.getElementById("root").innerHTML =
      `<div class="card"><div class="empty">not reachable</div></div>`;
  }
}
tick(); setInterval(tick, 60000);
