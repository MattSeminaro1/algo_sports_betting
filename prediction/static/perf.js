// Performance: what went in, what came back, and what the entries say.
//
// Polled once a minute, not once a second. An account moves when an entry
// settles, and a SQLite read per second buys nothing.

function card(title, inner, note){
  return `<div class="card"><div class="k" style="margin-bottom:10px">${title}</div>`
       + inner + (note ? `<div class="note">${note}</div>` : "") + `</div>`;
}

function kv(k, v, cls){
  return `<div class="kv"><div class="k">${k}</div>
          <div class="v ${cls||""}">${v}</div></div>`;
}

function signClass(c){ return c>0 ? "good" : (c<0 ? "bad" : ""); }

function render(d){
  const root = document.getElementById("root");
  const sub = document.getElementById("sub");
  if(d.error){ root.innerHTML = `<div class="card bad">${d.error}</div>`; return; }

  const a = d.account;
  let h = "";

  if(a){
    h += card("Account",
      `<div class="grid">`
      + kv("balance", money(a.credit_cents))
      + kv("withdrawable", money(a.withdrawable_cents))
      + kv("deposited", money(a.deposited_cents))
      + kv("won", money(a.won_cents))
      + `</div>`,
      // The gap this page cannot close yet, stated where the number is rather
      // than in a footnote: deposited is a LIFETIME total and PrizePicks
      // exposes no withdrawals figure, so balance-minus-deposited reads as a
      // loss for anyone who has ever cashed out.
      d.withdrawals_known === false
        ? `withdrawals are not tracked yet — "deposited" is a lifetime total
           and cannot be netted against cash-outs, so treat any
           balance-minus-deposited figure as a floor, not a result`
        : "");
  } else {
    h += card("Account",
      `<div class="empty">no account snapshot stored yet</div>`,
      `run <code>python -m prediction.pp_account --login</code> once, then
       <code>python -m prediction.pp_account</code> to pull balances`);
  }

  h += card("Entries",
    `<div class="grid">`
    + kv("placed", d.entries ?? "—")
    + kv("settled", d.settled ?? "—")
    + kv("open stake", money(d.open_stake_cents))
    + kv("settled stake", money(d.settled_stake_cents))
    + kv("returned", money(d.returned_cents))
    + kv("net", money(d.net_cents), signClass(d.net_cents))
    // null rather than a fake number: with nothing settled there is no return
    // to divide by, and 0% would read as breaking even.
    + kv("ROI", d.roi==null ? "—" : pct(d.roi),
         d.roi==null ? "" : signClass(d.roi))
    + `</div>`,
    d.settled === 0 && d.entries > 0
      ? "nothing has settled yet, so ROI has no denominator" : "");

  const s = d.series || [];
  if(s.length > 1){
    // Balance over time. The series starts when polling started -- PrizePicks
    // reports a lifetime cumulative deposit total and no history, so earlier
    // points cannot be recovered, only accumulated from here.
    const vals = s.map(r => r.credit_cents ?? 0);
    const mx = Math.max(...vals, 1);
    h += card("Balance since logging began",
      `<div class="bars">` + s.map(r =>
        `<i style="height:${Math.max(2,(r.credit_cents??0)/mx*34)}px"
            title="${money(r.credit_cents)}"></i>`).join("") + `</div>`,
      `${s.length} snapshots`);
  } else {
    h += card("Balance over time",
      `<div class="empty">one snapshot so far</div>`,
      `the series builds from here — PrizePicks reports a lifetime total, not a
       history, so nothing before the first poll can be recovered`);
  }

  root.innerHTML = h;
  const st = d.stats || {};
  sub.textContent = st.snapshot_age_s == null
    ? "no data yet"
    : `${st.entries||0} entries · last polled ${ageTxt(st.snapshot_age_s)} ago`;
}

async function tick(){
  try{
    render(await (await fetch("/api/account",{cache:"no-store"})).json());
  }catch(e){
    document.getElementById("sub").textContent = "not reachable";
  }
}
tick(); setInterval(tick, 60000);
