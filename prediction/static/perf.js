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

function render(d){
  const root = document.getElementById("root");
  const sub  = document.getElementById("sub");
  if(d.error){ root.innerHTML = `<div class="card bad">${d.error}</div>`; return; }

  let h = chips(d.ranges, d.range);

  // ---- deposits and withdrawals ----
  if(d.transactions_available){
    h += card("Money in and out",
      `<div class="grid">`
      + kv("deposited", money(d.deposits_cents))
      + kv("withdrawn", money(d.withdrawals_cents))
      + kv("net in", money(d.net_deposited_cents), signClass(-d.net_deposited_cents))
      + kv("deposits", d.n_deposits)
      + kv("withdrawals", d.n_withdrawals)
      + `</div>`,
      d.other ? `${d.other.n} transaction(s) worth ${money(d.other.cents)} did not
                 map to a deposit or a withdrawal and are excluded from both
                 totals — listed below as "other"` : "");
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
    h += card("Transactions",
      `<table><thead><tr><th>date</th><th>type</th><th class="num">amount</th>
       <th>status</th><th>method</th></tr></thead><tbody>`
      + txns.map(t => `<tr>
          <td>${(t.created_at||"").slice(0,10)}</td>
          <td class="${t.kind==='deposit'?'':(t.kind==='withdrawal'?'good':'dim')}">${t.kind}</td>
          <td class="num">${money(t.amount_cents)}</td>
          <td class="dim">${t.status||"—"}</td>
          <td class="dim">${t.method||"—"}</td></tr>`).join("")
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

async function tick(){
  try{
    render(await (await fetch(`/api/performance?range=${encodeURIComponent(RANGE)}`,
                              {cache:"no-store"})).json());
  }catch(e){
    document.getElementById("sub").textContent = "not reachable";
  }
}
tick(); setInterval(tick, 60000);
