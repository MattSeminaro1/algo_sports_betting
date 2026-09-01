// Ops: type an instruction, watch it land.
//
// The instruction goes to /api/instruct, which is behind the same pairing
// token as every other route. That is the reason typed instructions come in
// through the UI rather than over ntfy: a public topic cannot authenticate the
// sender, and free text becomes a prompt with commit access.

const esc = s => String(s==null?"":s).replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

function card(title, inner, note, cls){
  return `<div class="card"><div class="k" style="margin-bottom:10px">${title}</div>`
       + inner + (note?`<div class="note ${cls||""}">${note}</div>`:"") + `</div>`;
}

async function send(){
  const ta = document.getElementById("text");
  const btn = document.getElementById("send");
  const st = document.getElementById("status");
  const text = ta.value.trim();
  if(!text){ st.textContent = "type something first"; return; }
  btn.disabled = true; st.textContent = "queuing…";
  try{
    const r = await fetch("/api/instruct", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({text})});
    const d = await r.json();
    if(d.error){ st.innerHTML = `<span class="bad">${esc(d.error)}</span>`; }
    else { st.innerHTML = `<span class="good">queued as #${d.id}</span>`;
           ta.value = ""; }
  }catch(e){ st.innerHTML = `<span class="bad">could not queue</span>`; }
  btn.disabled = false;
  tick();
}

// Which job's detail is expanded. Kept across the 5s refresh, or reading a
// diff would be impossible -- it would collapse under you every few seconds.
let open = null;

function jobRow(j){
  const cls = j.status==="done" ? "good"
            : (j.status==="failed" ? "bad"
            : (j.status==="running" ? "warn" : "dim"));
  const r = j.result || {};
  let detail = "";
  if(j.status==="done" && r.sha){
    detail = `committed <b>${esc(r.sha)}</b>`
           + (r.pushed ? " · pushed" : ` · <span class="bad">push failed</span>`)
           + (r.restart_needed ? ` · <span class="warn">restarted</span>` : "")
           + (r.files && r.files.length
               ? `<div class="note">${esc(r.files.join(", ")).slice(0,240)}</div>` : "");
  } else if(j.status==="done"){
    detail = esc(r.note||"done");
  } else if(j.status==="failed"){
    detail = `<span class="bad">${esc(r.why||"failed")}</span>`;
  } else if(j.status==="running"){
    detail = `<span class="warn">working…</span>`;
  }

  const has = r.patch || r.said || r.stat;
  let rows = `<tr class="${has?'clickable':''}" data-job="${j.id}">
    <td class="dim">#${j.id}</td>
    <td>${esc(j.text).slice(0,160)}</td>
    <td class="${cls}">${j.status}</td>
    <td>${detail}${has?' <span class="dim">·  tap</span>':''}</td></tr>`;

  if(open === j.id && has){
    let body = "";
    if(r.stat)  body += `<pre>${esc(r.stat)}</pre>`;
    if(r.patch) body += `<pre class="patch">${esc(r.patch)}</pre>`
                      + (r.patch_truncated
                          ? `<div class="note">diff truncated — see ${esc(r.sha)} in git</div>` : "");
    if(r.said)  body += `<div class="k" style="margin-top:10px">what it said</div>`
                      + `<pre>${esc(r.said)}</pre>`;
    rows += `<tr><td colspan="4" class="detail">${body}</td></tr>`;
  }
  return rows;
}

function render(d){
  const root = document.getElementById("root");
  const sub = document.getElementById("sub");
  if(d.error){ root.innerHTML = `<div class="card bad">${esc(d.error)}</div>`; return; }

  let h = "";
  const f = d.findings || [];
  h += card("Watchdog",
    f.length
      ? `<table><tbody>` + f.map(x =>
          `<tr><td class="bad">${esc(x.title)}</td>
               <td class="note">${esc(x.body)}</td></tr>`).join("")
        + `</tbody></table>`
      : `<div class="empty good">all checks pass</div>`);

  const jobs = d.jobs || [];
  h += card("Instructions",
    jobs.length
      ? `<table><thead><tr><th></th><th>asked</th><th>status</th><th></th>
         </tr></thead><tbody>` + jobs.map(jobRow).join("") + `</tbody></table>`
      : `<div class="empty">nothing sent yet</div>`);
  root.innerHTML = h;
  root.querySelectorAll("tr.clickable").forEach(tr => {
    tr.onclick = () => {
      const id = Number(tr.dataset.job);
      open = (open === id) ? null : id;
      tick();
    };
  });

  // A queued job with no daemon looks exactly like a job being worked on.
  // Say which, or the page quietly lies while nothing happens.
  const age = d.daemon_seen_s;
  const queued = jobs.some(j => j.status==="queued" || j.status==="running");
  if(age == null){
    sub.innerHTML = `<span class="bad">agent daemon has never run</span> —
      start it: <code>python -m run.agent_daemon</code>`;
  } else if(age > 900 && queued){
    sub.innerHTML = `<span class="bad">daemon last seen ${ageTxt(age)} ago</span>
      — queued work is not being picked up`;
  } else {
    sub.innerHTML = `daemon last seen ${ageTxt(age)} ago`;
  }
}

async function restart(){
  const st = document.getElementById("status");
  st.textContent = "restarting…";
  try{
    const r = await fetch("/api/instruct", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({kind:"restart"})});
    const d = await r.json();
    st.innerHTML = d.error ? `<span class="bad">${esc(d.error)}</span>`
                           : `<span class="good">restart queued</span>`;
  }catch(e){ st.innerHTML = `<span class="bad">could not queue</span>`; }
  tick();
}

async function tick(){
  try{ render(await (await fetch("/api/ops",{cache:"no-store"})).json()); }
  catch(e){ document.getElementById("sub").textContent = "not reachable"; }
}
tick(); setInterval(tick, 5000);
