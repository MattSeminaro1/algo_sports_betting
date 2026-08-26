// Status readout. Answers the only two questions that matter while capturing:
// is the bridge connected, and are frames actually flowing?

function render(s) {
  const dot = document.getElementById("dot");
  const state = document.getElementById("state");
  const hint = document.getElementById("hint");

  if (!s) {
    state.textContent = "no capture yet";
    hint.innerHTML = "Open a PrizePicks page with the bridge " +
                     "running:<br><code>python -m prediction.pickem_bridge</code>";
    return;
  }

  dot.className = "dot " + (s.connected ? "on" : "off");
  state.textContent = s.connected ? "bridge connected" : "bridge unreachable";
  for (const k of ["sent", "buffered", "dropped", "connects"]) {
    document.getElementById(k).textContent = s[k] === undefined ? "–" : s[k];
  }

  if (!s.connected) {
    hint.innerHTML = "Start the bridge:<br>" +
                     "<code>python -m prediction.pickem_bridge</code>";
  } else if (!s.sent) {
    // Connected but silent is the genuinely interesting failure: it means the
    // page delivers prices some way the hook does not cover.
    hint.textContent = "Connected but nothing captured yet. Click into a " +
                       "market — if this stays at zero, prices arrive by a " +
                       "path the hook doesn't see.";
  } else {
    hint.textContent = "Capturing. Leave this tab open.";
  }
}

chrome.storage.local.get("pickemCapture", (r) => render(r && r.pickemCapture));
setInterval(() => {
  chrome.storage.local.get("pickemCapture", (r) => render(r && r.pickemCapture));
}, 1000);
