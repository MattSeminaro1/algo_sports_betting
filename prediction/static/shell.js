// Shared by every page: formatting helpers, the per-book table, and the nav.
//
// Loaded before each page's own script, so a page can assume these exist. Kept
// in one file rather than copied per page because bookRows in particular has
// already been duplicated once in this codebase and drifted.

const pct = v => v==null ? "—" : (v*100).toFixed(1)+"%";
// Null-guarded like pct above. `null >= 0` is TRUE in JavaScript, so without
// the check sgn(null) returns "+0.0%" -- a missing number rendered as a real
// one, which is the worst possible failure for a figure someone bets on.
const sgn = v => v==null ? "—" : (v>=0?"+":"")+(v*100).toFixed(1)+"%";
const am = v => v==null ? "—" : (v>0?"+"+v:""+v);
// Money arrives as integer cents everywhere, because the API speaks cents and
// the store keeps it that way. Formatting is the only place it becomes a
// decimal, so no arithmetic ever runs on a float dollar.
const money = c => c==null ? "—"
  : (c<0?"-":"") + "$" + (Math.abs(c)/100).toFixed(2);
// Age is the number that decides whether an in-play quote means anything.
const ageTxt = s => s==null ? "—"
  : (s<90 ? s.toFixed(0)+"s" : (s<5400 ? (s/60).toFixed(0)+"m"
                                       : (s/3600).toFixed(1)+"h"));

// One rung's per-book prices: who posted what, and how far each sits from its
// peers. Shared by the free detail panel and the paid refresh.
function bookRows(q){
  let h="";
  q.books.forEach((b,i)=>{
    const dl = b.delta==null ? '<span class="dim">—</span>'
      : `<span class="${Math.abs(b.delta)>0.04?'bad':'dim'}">${sgn(b.delta)}</span>`;
    // Green under 2 min, red past 10.
    const ac = b.fresh?"good":(b.stale?"bad":"dim");
    if(i) h+=`<tr>`;
    h+=`<td>${b.book}</td><td>${am(b.over_american)}</td>
        <td>${am(b.under_american)}</td>
        <td>${b.p_over==null?'<span class="dim">one-sided</span>':pct(b.p_over)}</td>
        <td>${dl}</td>
        <td class="${ac}">${ageTxt(b.age_seconds)}</td></tr>`;
  });
  return h;
}

// The nav is built here rather than written into each page's HTML so adding a
// page is one edit, and so the active link cannot fall out of sync with the
// URL that is actually open.
const PAGES = [
  {href:"/",             label:"Slip"},
  {href:"/recommendations", label:"Recommendations"},
  {href:"/performance",  label:"Performance"},
  {href:"/coverage",     label:"Coverage"},
  {href:"/health",       label:"Health"},
  {href:"/ops",          label:"Ops"},
  {href:"/docs",         label:"Docs"},
];

function renderNav(){
  const el = document.getElementById("nav");
  if(!el) return;
  const here = location.pathname.replace(/\/+$/, "") || "/";
  el.innerHTML = PAGES.map(p => {
    const on = (p.href === "/" ? here === "/" : here.startsWith(p.href));
    return `<a href="${p.href}" class="${on?'on':''}">${p.label}</a>`;
  }).join("");
}
renderNav();
