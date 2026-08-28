// Runs in the page's MAIN world at document_start, before the app boots.
//
// Purpose: find out HOW DraftKings Predictions delivers prices. We do not know
// whether it streams over WebSocket, polls REST, or uses server-sent events, so
// this wraps all three and reports what it sees. It interprets nothing.
//
// MAIN world is required because an isolated content script cannot see the
// page's WebSocket object at all -- it gets its own separate global. The cost
// is that chrome.* APIs are unavailable here, so findings are handed to
// relay.js (isolated world) via window.postMessage.
//
// READ-ONLY. Outbound frames are observed for diagnostics but never modified,
// injected, or replayed. Nothing here can place an order.
//
// The overriding rule is DO NOT BREAK THE PAGE. Every hook delegates to the
// native implementation first and wraps its own bookkeeping in try/catch: if
// capture throws, the user's session must carry on unaffected.

(() => {
  "use strict";

  const TAG = "__DKEX_CAPTURE__";
  const MAX_BODY = 200000;   // don't post megabyte payloads through postMessage
  const MAX_SEND = 4000;

  // ...except for the endpoints that ARE the board. /projections runs past
  // 200KB, so the default cap delivered a truncated body that would not parse,
  // and the live board was unusable -- which is why a slip leg whose line was
  // added after the 17:00 scrape could not be resolved at all. postMessage does
  // a structured clone, so this is not free; it is raised only for the handful
  // of URLs whose whole point is bulk.
  const BIG_BODY = 12 * 1024 * 1024;
  const BIG_URLS = ["api.prizepicks.com/projections",
                    "api.prizepicks.com/leagues"];

  function bodyCap(url) {
    const u = String(url || "");
    return BIG_URLS.some((s) => u.includes(s)) ? BIG_BODY : MAX_BODY;
  }

  function emit(kind, payload) {
    try {
      window.postMessage(Object.assign({ [TAG]: true, kind, ts: Date.now() },
                                       payload), "*");
    } catch (_) { /* capture must never surface an error to the page */ }
  }

  // ---------------------------------------------------------------- WebSocket
  // Kept so the heartbeat can report whether our subclass is still installed --
  // a page that reassigns window.WebSocket after us would silently un-hook it.
  let CapturingWebSocketRef = null;

  const NativeWS = window.WebSocket;
  if (NativeWS) {
    // `class extends` rather than a wrapper function so `instanceof WebSocket`
    // and the static constants keep working for the page's own code.
    class CapturingWebSocket extends NativeWS {
      constructor(url, protocols) {
        super(url, protocols);
        const u = String(url);
        emit("ws_open", { url: u });
        try {
          this.addEventListener("message", (ev) => {
            try {
              if (typeof ev.data === "string") {
                emit("ws_recv", {
                  url: u,
                  data: ev.data.length > MAX_BODY
                    ? ev.data.slice(0, MAX_BODY) : ev.data,
                  truncated: ev.data.length > MAX_BODY,
                });
              } else {
                // Binary frames are worth knowing about even unparsed -- they
                // would mean protobuf/msgpack and a very different parser.
                const n = ev.data && ev.data.byteLength;
                emit("ws_binary", { url: u, bytes: n === undefined ? -1 : n });
              }
            } catch (_) {}
          });
          this.addEventListener("close", () => emit("ws_close", { url: u }));
        } catch (_) {}
      }

      send(data) {
        try {
          if (typeof data === "string") {
            // `this.url` is a standard WebSocket property, so no bookkeeping
            // of our own is needed to know which socket this is.
            emit("ws_send", { url: String(this.url || ""),
                              data: data.slice(0, MAX_SEND) });
          }
        } catch (_) {}
        return super.send(data);   // always delegate, whatever capture did
      }
    }
    try {
      window.WebSocket = CapturingWebSocket;
      CapturingWebSocketRef = CapturingWebSocket;
    } catch (_) {}
  }

  // --------------------------------------------------------------------- fetch
  const nativeFetch = window.fetch;
  if (nativeFetch) {
    window.fetch = function (input, init) {
      const url = (() => {
        try { return String(input && input.url ? input.url : input); }
        catch (_) { return ""; }
      })();
      const p = nativeFetch.apply(this, arguments);
      try {
        p.then((res) => {
          try {
            // clone() so reading the body here does not consume the stream the
            // page is about to read. Without this the app breaks.
            res.clone().text().then((t) => {
              const cap = bodyCap(url);
              emit("fetch", {
                url, status: res.status,
                data: t.length > cap ? t.slice(0, cap) : t,
                truncated: t.length > cap,
                full_bytes: t.length,
              });
            }).catch(() => {});
          } catch (_) {}
          return res;
        }).catch(() => {});
      } catch (_) {}
      return p;
    };
  }

  // ----------------------------------------------------------------------- XHR
  const NativeXHR = window.XMLHttpRequest;
  if (NativeXHR) {
    const open = NativeXHR.prototype.open;
    const send = NativeXHR.prototype.send;
    NativeXHR.prototype.open = function (method, url) {
      try { this.__dkex_url = String(url); this.__dkex_method = method; } catch (_) {}
      return open.apply(this, arguments);
    };
    NativeXHR.prototype.send = function () {
      try {
        this.addEventListener("load", () => {
          try {
            const t = (this.responseType === "" || this.responseType === "text")
              ? this.responseText : null;
            if (t) {
              const cap = bodyCap(this.__dkex_url);
              emit("xhr", {
                url: this.__dkex_url || "", status: this.status,
                data: t.length > cap ? t.slice(0, cap) : t,
                truncated: t.length > cap,
                full_bytes: t.length,
              });
            }
          } catch (_) {}
        });
      } catch (_) {}
      return send.apply(this, arguments);
    };
  }

  // --------------------------------------------------------- EventSource (SSE)
  const NativeES = window.EventSource;
  if (NativeES) {
    class CapturingEventSource extends NativeES {
      constructor(url, cfg) {
        super(url, cfg);
        const u = String(url);
        emit("sse_open", { url: u });
        try {
          this.addEventListener("message", (ev) => {
            try {
              emit("sse", { url: u, data: String(ev.data).slice(0, MAX_BODY) });
            } catch (_) {}
          });
        } catch (_) {}
      }
    }
    try { window.EventSource = CapturingEventSource; } catch (_) {}
  }

  // Heartbeat, not just a one-shot announcement.
  //
  // hook.js and relay.js both run at document_start, so a single emit here can
  // land before the relay has registered its message listener -- postMessage is
  // not buffered, so that frame is simply lost and the bridge shows a connected
  // extension sending nothing, which is indistinguishable from a broken hook.
  // The manifest now loads relay first, and these repeats make the ordering
  // irrelevant either way.
  //
  // The heartbeat then keeps answering the question the first frame answered:
  // capture is alive, the page just is not talking. A silent bridge is
  // ambiguous; a bridge receiving heartbeats and nothing else is not.
  let beats = 0;
  const beat = () => {
    emit("hook_installed", {
      url: String(location.href),
      beat: beats,
      wsHooked: window.WebSocket === CapturingWebSocketRef,
    });
    beats += 1;
    if (beats < 4) setTimeout(beat, beats * 500);
    else setTimeout(beat, 30000);   // slow heartbeat for the rest of the session
  };
  beat();
})();
