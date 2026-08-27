// Reads the slip you are BUILDING, which never touches the network.
//
// Measured 2026-08-26: a session with a slip open produced 271 HTTP frames and
// not one of them carried it -- no POST, no preview endpoint, no websocket
// send. PrizePicks holds an unplaced slip in client state until submit, so the
// transport hooks in hook.js cannot see it by construction. The rendered page
// is the only place it exists.
//
// READ-ONLY, AND STRICTLY SO. This queries and observes. It never sets a
// property, dispatches an event, clicks anything, or writes to the page. It
// cannot build or submit an entry -- it reads the one you built, the same way
// you read it with your eyes.
//
// Runs in the ISOLATED world, so the page cannot see this code, its variables,
// or its observer. Unlike hook.js it replaces none of the page's globals, so it
// leaves no `fetch.toString()`-style signature behind. Findings go to relay.js
// through an isolated-world global rather than postMessage, which would
// broadcast them back into the page.
//
// WHY IT SHIPS TEXT RATHER THAN A PARSE
// -------------------------------------
// Every parser written against a guessed schema this project has produced was
// wrong. Class names are generated and change per release; the visible text
// does not. So this locates the slip by CONTENT -- the side tokens and the
// multiplier -- captures its innerText, and lets Python do the parsing, where a
// fix is a re-read of stored frames rather than another browser round trip.
// The structured guess it also sends is a convenience, not the source of truth.

(() => {
  "use strict";

  const POLL_MS = 1500;
  const MAX_TEXT = 6000;

  // PrizePicks labels the two sides "More"/"Less" in the UI while the API calls
  // them over/under. Accept both vocabularies rather than betting on either.
  const SIDE_RE = /^\s*(more|less|over|under)\s*$/i;
  const MULT_RE = /(\d+(?:\.\d+)?)\s*x\b/i;

  let lastSent = "";

  function leafSideTokens() {
    const out = [];
    const walker = document.createTreeWalker(document.body,
                                             NodeFilter.SHOW_ELEMENT);
    let n;
    while ((n = walker.nextNode())) {
      if (n.children.length) continue;              // leaves only
      const t = n.textContent;
      if (t && t.length < 12 && SIDE_RE.test(t)) out.push(n);
    }
    return out;
  }

  function commonAncestor(nodes) {
    if (!nodes.length) return null;
    let a = nodes[0];
    for (let i = 1; i < nodes.length; i++) {
      let b = nodes[i];
      while (a && !a.contains(b)) a = a.parentElement;
      if (!a) return null;
    }
    // climb a little further: the side token's container usually excludes the
    // payout figure, which sits alongside the rows rather than inside them
    let up = 0;
    while (a && a.parentElement && up < 4 && !MULT_RE.test(a.innerText || "")) {
      a = a.parentElement;
      up += 1;
    }
    return a;
  }

  function scan() {
    let tokens;
    try {
      tokens = leafSideTokens();
    } catch (_) {
      return;
    }
    if (!tokens.length) return;

    const root = commonAncestor(tokens);
    if (!root) return;

    let text = "";
    try {
      text = (root.innerText || "").trim();
    } catch (_) {
      return;
    }
    if (!text || text.length > MAX_TEXT * 4) return;   // whole page, not a slip

    // WHICH SIDE IS SELECTED IS NOT IN THE TEXT.
    //
    // Measured: the panel renders BOTH "More" and "Less" for every leg, so
    // innerText alone cannot say which one you picked -- the choice is marked
    // visually. Parsing text only would have silently guessed the side, which
    // inverts the leg and the EV with it.
    //
    // So capture what could carry the mark -- aria state, data attributes,
    // classes, and the computed styles that a highlighted button differs in --
    // and let Python decide which signal actually separates them. Reading
    // computed style is a read; nothing here changes the page.
    const sides = [];
    for (const tok of tokens) {
      const attrs = {};
      try {
        for (const a of tok.attributes) attrs[a.name] = String(a.value).slice(0, 120);
      } catch (_) {}
      let cs = {};
      try {
        const s = getComputedStyle(tok);
        cs = {
          backgroundColor: s.backgroundColor, color: s.color,
          borderColor: s.borderColor, fontWeight: s.fontWeight,
          opacity: s.opacity,
        };
      } catch (_) {}
      const par = tok.parentElement;
      let parAttrs = {};
      try {
        if (par) for (const a of par.attributes) {
          parAttrs[a.name] = String(a.value).slice(0, 120);
        }
      } catch (_) {}
      sides.push({
        text: (tok.textContent || "").trim(),
        tag: tok.tagName,
        attrs,
        style: cs,
        parent_tag: par ? par.tagName : null,
        parent_attrs: parAttrs,
      });
    }

    const m = MULT_RE.exec(text);

    const payload = {
      kind: "dom_slip",
      url: location.href,
      n_side_tokens: tokens.length,
      multiplier_text: m ? m[0] : null,
      multiplier: m ? parseFloat(m[1]) : null,
      text: text.slice(0, MAX_TEXT),
      sides: sides.slice(0, 24),
    };

    // Change-detection must include the side markers: switching More -> Less
    // leaves the text identical and only the styling moves. Signing on text
    // alone would drop exactly the edit that matters most.
    const sig = payload.text + "|" + payload.multiplier_text + "|" +
      sides.map((s) => s.text + JSON.stringify(s.attrs) +
                       (s.style && s.style.backgroundColor) +
                       JSON.stringify(s.parent_attrs)).join("~");
    if (sig === lastSent) return;
    lastSent = sig;

    try {
      if (typeof window.__pickemSend === "function") window.__pickemSend(payload);
    } catch (_) {}
  }

  function start() {
    if (typeof window.__pickemSend !== "function") {
      return setTimeout(start, 500);     // relay.js not up yet
    }
    setInterval(scan, POLL_MS);
    try {
      // A MutationObserver alone would fire on every streamed line update, and
      // the poll alone would miss fast edits. Both, with change-detection above
      // collapsing the duplicates.
      const obs = new MutationObserver(() => scan());
      obs.observe(document.body, { childList: true, subtree: true,
                                   characterData: true });
    } catch (_) {}
    scan();
    console.log("[pickem-capture] dom reader active (read-only)");
  }

  if (document.body) start();
  else document.addEventListener("DOMContentLoaded", start, { once: true });
})();
