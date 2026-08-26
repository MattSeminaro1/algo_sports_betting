// Runs in the ISOLATED world. Bridges hook.js (which can see the page but not
// chrome.*) to the local capture process.
//
// Why the extension dials the bridge rather than the reverse: a browser cannot
// accept inbound connections. So this holds the socket, buffers while it is
// down, and reconnects with backoff.
//
// The connection lives in the content script rather than a service worker
// because MV3 service workers are terminated when idle, and a killed worker
// silently stops capture. The cost is one socket per tab, which the bridge
// handles fine and which is honest about its lifetime: capture runs exactly as
// long as the page is open.

(() => {
  "use strict";

  const TAG = "__DKEX_CAPTURE__";
  const BRIDGE = "ws://127.0.0.1:8787";
  const MAX_BUFFER = 5000;      // frames held while disconnected

  let sock = null;
  let connected = false;
  let backoff = 1000;
  const buffer = [];
  const stats = { sent: 0, buffered: 0, dropped: 0, connects: 0 };

  function publishStats() {
    try {
      chrome.storage.local.set({
        dkexCapture: Object.assign({ connected, at: Date.now() }, stats),
      });
    } catch (_) {}
  }

  function connect() {
    try {
      sock = new WebSocket(BRIDGE);
    } catch (_) {
      return schedule();
    }

    sock.addEventListener("open", () => {
      connected = true;
      backoff = 1000;
      stats.connects += 1;
      // Drain anything captured before the bridge was up. Ordering is kept:
      // these were observed first, so they must be delivered first.
      while (buffer.length && sock.readyState === WebSocket.OPEN) {
        sock.send(buffer.shift());
        stats.sent += 1;
      }
      publishStats();
      console.log("[dkex-capture] bridge connected");
    });

    sock.addEventListener("close", () => {
      connected = false;
      publishStats();
      schedule();
    });

    // 'error' is followed by 'close', so reconnect is handled there. Logging it
    // separately makes "is the bridge even running?" obvious in the console.
    sock.addEventListener("error", () => {
      if (!connected) {
        console.warn("[dkex-capture] cannot reach bridge at " + BRIDGE +
                     " -- is `python -m prediction.dkex_bridge` running?");
      }
    });
  }

  function schedule() {
    setTimeout(connect, backoff);
    backoff = Math.min(backoff * 2, 30000);
  }

  window.addEventListener("message", (ev) => {
    // Only accept messages this page posted to itself; anything else is not
    // ours. hook.js runs in the same page, so ev.source is always window.
    if (ev.source !== window) return;
    const d = ev.data;
    if (!d || d[TAG] !== true) return;

    let line;
    try {
      line = JSON.stringify(d);
    } catch (_) {
      return;
    }

    if (connected && sock && sock.readyState === WebSocket.OPEN) {
      try {
        sock.send(line);
        stats.sent += 1;
      } catch (_) {
        buffer.push(line);
      }
    } else if (buffer.length < MAX_BUFFER) {
      buffer.push(line);
      stats.buffered = buffer.length;
    } else {
      // Bounded so a long outage cannot grow the tab's memory without limit.
      stats.dropped += 1;
    }

    if ((stats.sent + stats.dropped) % 200 === 0) publishStats();
  }, false);

  connect();
  console.log("[dkex-capture] relay active on " + location.host);
})();
