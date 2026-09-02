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

function chips(ranges, active){
  return `<nav class="chips">` + (ranges||[]).map(r =>
    `<a href="#" data-range="${r.key}" class="${r.key===active?'on':''}"
        >${r.label}</a>`).join("") + `</nav>`;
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

function render(d){
  const root = document.getElementById("root");
  const sub  = document.getElementById("sub");
  if(d.error){ root.innerHTML = `<div class="card bad">${d.error}</div>`; return; }

  let h = chips(d.ranges, d.range);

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
    + `</div>`,
    d.entries === 0 ? "no entries in this window"
      : (d.settled === 0 ? "nothing settled in this window, so ROI has no denominator" : ""));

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

  root.innerHTML = h;
  root.querySelectorAll(".chips a").forEach(a => {
    a.onclick = ev => {
      ev.preventDefault();
      RANGE = a.dataset.range;
      remember("perfRange", RANGE);
      tick();
    };
  });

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
