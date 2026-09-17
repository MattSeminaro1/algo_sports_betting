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

  const TAG = "__DKEX_CAPTURE__";   // hook.js is shared verbatim, so the tag is too
  const BRIDGE = "ws://127.0.0.1:8788";
  const MAX_BUFFER = 5000;      // frames held while disconnected

  // Market data expires. On 2026-08-26 a series of bridge restarts left this
  // buffer holding ~40 minutes of quotes, and flushing them on reconnect made
  // a 12:51 price look current at 13:15 -- which read downstream as a 7-cent
  // gap against Kalshi that did not exist. A stale price is worse than no
  // price, because absence is obvious and staleness is not.
  //
  // Frames older than this are dropped rather than delivered. The bridge still
  // records what it receives; it simply never receives quotes that expired
  // while it was down.
  const MAX_BUFFER_AGE_MS = 30000;

  let sock = null;
  let connected = false;
  let backoff = 1000;
  const buffer = [];
  const stats = { sent: 0, buffered: 0, dropped: 0, expired: 0, connects: 0 };

  function publishStats() {
    try {
      chrome.storage.local.set({
        pickemCapture: Object.assign({ connected, at: Date.now() }, stats),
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
      // Drain what was captured while the bridge was down -- but only what is
      // still current. Ordering is kept among survivors: they were observed in
      // this order, so they must be delivered in it.
      const cutoff = Date.now() - MAX_BUFFER_AGE_MS;
      let expired = 0;
      while (buffer.length && sock.readyState === WebSocket.OPEN) {
        const item = buffer.shift();
        if (item.ts < cutoff) {
          expired += 1;
          continue;
        }
        sock.send(item.line);
        stats.sent += 1;
      }
      stats.expired += expired;
      stats.buffered = buffer.length;
      publishStats();
      console.log("[pickem-capture] bridge connected" +
                  (expired ? ` (dropped ${expired} expired frames)` : ""));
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
        console.warn("[pickem-capture] cannot reach bridge at " + BRIDGE +
                     " -- is the board_live service (phx/board_live) running?");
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

    // Buffered entries carry their capture time so expiry can be judged on
    // flush -- the raw frame's own `ts`, not when we happened to queue it.
    const item = { ts: (d && d.ts) || Date.now(), line };

    if (connected && sock && sock.readyState === WebSocket.OPEN) {
      try {
        sock.send(line);
        stats.sent += 1;
      } catch (_) {
        buffer.push(item);
      }
    } else if (buffer.length < MAX_BUFFER) {
      buffer.push(item);
      stats.buffered = buffer.length;
    } else {
      // Bounded so a long outage cannot grow the tab's memory without limit.
      stats.dropped += 1;
    }

    if ((stats.sent + stats.dropped) % 200 === 0) publishStats();
  }, false);

  // Direct channel for other ISOLATED-world scripts (dom.js).
  //
  // Deliberately NOT window.postMessage: postMessage crosses worlds -- that is
  // exactly how hook.js reaches us from the MAIN world -- so using it here
  // would broadcast everything we read off the page back INTO the page, where
  // the site's own scripts could see it. An isolated-world global cannot be
  // reached from the page at all, so this keeps DOM reads one-way.
  window.__pickemSend = (obj) => {
    try {
      const line = JSON.stringify(Object.assign({ [TAG]: true, ts: Date.now() },
                                                obj));
      if (connected && sock && sock.readyState === WebSocket.OPEN) {
        sock.send(line);
        stats.sent += 1;
      } else if (buffer.length < MAX_BUFFER) {
        buffer.push({ ts: Date.now(), line });
        stats.buffered = buffer.length;
      } else {
        stats.dropped += 1;
      }
    } catch (_) { /* reading the page must never throw into it */ }
  };

  connect();
  console.log("[pickem-capture] relay active on " + location.host);
})();
