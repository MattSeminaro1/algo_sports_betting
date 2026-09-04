// Analytics: run SQL against the archive from anywhere, phone included.
//
// The canned analyses come first and the SQL box second, on purpose. Nobody
// wants to type a join on a phone, and the questions worth asking most often
// are the ones already written down. The box is for the question the list did
// not anticipate.
//
// Every query runs read-only, time-bounded and row-capped server-side (see
// _query_ro in pickem_ui.py). This page enforces nothing itself and must not
// pretend to: client-side validation of SQL would be security theatre over a
// connection that is already incapable of writing.
//
// ASCII punctuation only. An earlier edit round-tripped this file through
// PowerShell and double-encoded every em-dash into mojibake; there is nothing
// here worth the risk of it happening again.

let META = null;
let LAST_SQL = "";

// Queries the user saves, kept in THIS BROWSER only. Deliberately not on the
// server: they are scratch notes, they differ per device, and syncing them
// would mean another table and a migration for something worth neither.
const SAVED_KEY = "algo.savedQueries";

function loadSaved(){
  try { return JSON.parse(localStorage.getItem(SAVED_KEY) || "[]"); }
  catch(e){ return []; }          // private window, cleared storage, whatever
}
function storeSaved(list){
  try { localStorage.setItem(SAVED_KEY, JSON.stringify(list.slice(0,50))); }
  catch(e){ /* nothing here is worth failing a render over */ }
}

function esc(s){
  return String(s==null?"":s).replace(/[&<>"']/g, c => ({
    "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
  }[c]));
}

function card(title, inner, note){
  return `<div class="card"><div class="k" style="margin-bottom:10px">${title}</div>`
       + inner + (note ? `<div class="note">${note}</div>` : "") + `</div>`;
}

function shell(){
  const saved = loadSaved();
  const ex = (META?.examples || []).map(e =>
    `<button class="qbtn" data-sql="${esc(e.sql)}" title="${esc(e.why)}">${esc(e.name)}</button>`
  ).join(" ");

  const views = (META?.views || []).map(v =>
    `<tr><td><a href="#" class="qview" data-name="${esc(v.name)}"><b>${esc(v.name)}</b></a>
     <div class="note">${esc(v.why)}</div></td>
     <td class="num dim">${v.rows==null?"-":v.rows.toLocaleString()}</td></tr>`
  ).join("");

  const savedBtns = saved.length
    ? saved.map(s =>
        `<button class="qbtn saved" data-sql="${esc(s.sql)}">${esc(s.name)}</button>`
      ).join(" ") + ` <button class="qbtn danger" id="clearSaved">clear</button>`
    : `<span class="dim">none yet, run something and press Save</span>`;

  return card("Ask", `
      <div class="qrow">${ex}</div>
      <textarea id="sql" rows="4" spellcheck="false"
        placeholder="SELECT tier, COUNT(*) legs, ROUND(AVG(over_hit),3) rate
FROM v_graded_legs GROUP BY tier">${esc(LAST_SQL)}</textarea>
      <div class="qrow">
        <button class="qbtn go" id="run">Run</button>
        <button class="qbtn" id="save">Save</button>
        <span class="dim" id="limits"></span>
      </div>`,
      "Read-only. Query the <b>views</b> below rather than joining the raw "
      + "tables: v_graded_legs already excludes lines priced after first "
      + "pitch, which a hand-written join silently includes.")
    + card("Saved", `<div class="qrow">${savedBtns}</div>`)
    + `<div id="out"></div>`
    + card("Views", `<table><tbody>${views}</tbody></table>`,
        "Tap a view to see its columns.");
}

function renderRows(d){
  const out = document.getElementById("out");
  if(d.error){
    out.innerHTML = card("Error", `<div class="empty">${esc(d.error)}</div>`);
    return;
  }
  if(!d.rows || !d.rows.length){
    out.innerHTML = card("Result", `<div class="empty">no rows</div>`,
      `${d.elapsed_ms} ms`);
    return;
  }
  const head = d.cols.map(c => `<th>${esc(c)}</th>`).join("");
  const body = d.rows.map(r =>
    "<tr>" + r.map(v =>
      `<td class="${typeof v === "number" ? "num" : ""}">${esc(v)}</td>`
    ).join("") + "</tr>").join("");
  out.innerHTML = card("Result",
    `<div class="wrap"><table><thead><tr>${head}</tr></thead>
     <tbody>${body}</tbody></table></div>`,
    `${d.rows.length} row(s), ${d.elapsed_ms} ms`
      + (d.truncated ? `, <b>truncated</b> - add a LIMIT to see the shape you meant` : ""));
}

async function run(sql){
  LAST_SQL = sql;
  const box = document.getElementById("sql");
  if(box) box.value = sql;
  document.getElementById("out").innerHTML =
    `<div class="card"><div class="empty">running...</div></div>`;
  try{
    const r = await fetch("/api/query?sql=" + encodeURIComponent(sql),
                          {cache:"no-store"});
    renderRows(await r.json());
  }catch(e){
    document.getElementById("out").innerHTML =
      `<div class="card"><div class="empty">not reachable</div></div>`;
  }
}

function wire(){
  document.querySelectorAll(".qbtn[data-sql]").forEach(b =>
    b.onclick = () => run(b.dataset.sql));

  document.querySelectorAll(".qview").forEach(a =>
    a.onclick = e => {
      e.preventDefault();
      run(`SELECT * FROM ${a.dataset.name} LIMIT 20`);
    });

  const box = document.getElementById("sql");
  document.getElementById("run").onclick = () => run(box.value);
  // Ctrl/Cmd+Enter runs, because a textarea swallows plain Enter and the
  // alternative is reaching for a button on every iteration.
  box.onkeydown = e => {
    if((e.ctrlKey || e.metaKey) && e.key === "Enter") run(box.value);
  };

  document.getElementById("save").onclick = () => {
    const sql = box.value.trim();
    if(!sql) return;
    const name = prompt("Name this query:", sql.slice(0, 40));
    if(!name) return;
    const list = loadSaved().filter(s => s.name !== name);
    list.unshift({name, sql});
    storeSaved(list);
    render();
  };

  const clear = document.getElementById("clearSaved");
  if(clear) clear.onclick = () => { storeSaved([]); render(); };

  const lim = document.getElementById("limits");
  if(lim && META?.limits){
    lim.textContent = `${META.limits.timeout_s}s / ${META.limits.max_rows} rows max`
      + ", Ctrl+Enter";
  }
}

function render(){
  document.getElementById("root").innerHTML = shell();
  wire();
}

async function boot(){
  try{
    META = await (await fetch("/api/query/meta",{cache:"no-store"})).json();
  }catch(e){ META = null; }
  render();
  const sub = document.getElementById("sub");
  const legs = (META?.views || []).find(v => v.name === "v_graded_legs");
  sub.textContent = legs && legs.rows
    ? `${legs.rows.toLocaleString()} graded legs, read-only`
    : "the archive, queryable";
  // Lead with the headline rather than an empty pane: the first thing anyone
  // opening this wants is the tier table.
  const first = (META?.examples || [])[0];
  if(first) run(first.sql);
}
boot();
