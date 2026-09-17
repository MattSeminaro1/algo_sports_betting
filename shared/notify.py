"""ntfy push, and the signed commands that come back.

OUTBOUND is easy: POST to ntfy.sh/<topic>. `batch_pickem.daily` has done it for
the nightly summary since long before this module.

INBOUND is the dangerous half, and the reason this file exists. An ntfy
notification can carry action buttons that fire an HTTP request when tapped, so
a phone can publish to a second topic that a daemon on this machine is
subscribed to. That turns a tap into "run something here".

WHY EVERY COMMAND IS SIGNED
---------------------------
ntfy.sh topics are PUBLIC. There is no account, no ACL, and no secret in a
topic name beyond how hard it is to guess -- anyone who knows or brute-forces
the string can publish to it. A daemon that ran whatever arrived on a topic
would be remote code execution for the whole internet, and the daemon this
feeds runs Claude with write access and pushes to main.

So the topic is treated as a public channel carrying signed messages, which is
what it is:

  * HMAC-SHA256 over the exact payload bytes, keyed on a secret that never
    travels through ntfy.
  * A timestamp, and anything older than MAX_AGE_S is refused -- so a captured
    command cannot be replayed tomorrow.
  * A nonce recorded on disk, refused the second time -- so a command captured
    in flight cannot be replayed twice within the window.

Compared side-by-side with hmac.compare_digest, so a wrong signature leaks no
prefix through timing.

WHAT THIS IS NOT
----------------
The secret sits in config.local.json in cleartext, and the command payload
itself is visible to anyone watching the topic (it is public). Signing proves
the command came from someone holding the secret; it does not hide what the
command was. That is the right trade here -- the payload is "re-run the
scraper" -- but it would not be if a command ever carried anything private.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path

from shared.config import _load_local

ROOT = Path(__file__).resolve().parent.parent
NONCE_FILE = ROOT / "data" / ".seen_nonces.json"
BASE = "https://ntfy.sh"
# A command older than this is refused. Long enough to tap a notification you
# noticed twenty minutes late; short enough that a captured payload is useless
# by the time anyone finds it.
MAX_AGE_S = 1800.0
NONCE_KEEP = 500


def alert_topic() -> str | None:
    return _load_local().get("ntfy_topic")


def command_topic() -> str | None:
    """Separate from the alert topic on purpose.

    The alert topic is subscribed to by a phone and is effectively read-only
    for it. The command topic is the one the daemon ACTS on, so it gets its own
    unguessable name -- and a leak of the alert topic, which is printed in logs
    and pasted into setup instructions, does not become the ability to trigger
    a run.
    """
    return _load_local().get("ntfy_command_topic")


def _secret() -> bytes | None:
    s = _load_local().get("ntfy_command_secret")
    return s.encode("utf-8") if s else None


def sign(payload: dict, secret: bytes | None = None) -> str:
    """Canonical JSON, then HMAC. Returns the payload as a signed string.

    Canonicalised with sorted keys and no spaces so the bytes signed here are
    the bytes verified there; a re-serialisation with different separators
    would produce a valid-looking payload with an invalid signature.
    """
    secret = secret or _secret()
    if not secret:
        raise RuntimeError("no ntfy_command_secret in config.local.json")
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    mac = hmac.new(secret, body.encode("utf-8"), hashlib.sha256).hexdigest()
    return json.dumps({"payload": payload, "sig": mac},
                      sort_keys=True, separators=(",", ":"))


def verify(raw: str, secret: bytes | None = None) -> tuple[dict | None, str]:
    """Check a received command. Returns (payload, reason).

    payload is None whenever the command must not be acted on, and `reason`
    always says which check refused it -- an unexplained silent drop is
    indistinguishable from the daemon being down.
    """
    secret = secret or _secret()
    if not secret:
        return None, "no ntfy_command_secret configured"
    try:
        env = json.loads(raw)
        payload, sig = env["payload"], env["sig"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None, "unparseable or unsigned"

    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    want = hmac.new(secret, body.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(str(sig), want):
        return None, "bad signature"

    ts = payload.get("ts")
    if not isinstance(ts, (int, float)):
        return None, "no timestamp"
    age = time.time() - float(ts)
    if age > MAX_AGE_S:
        return None, f"expired ({age/60:.0f} min old, max {MAX_AGE_S/60:.0f})"
    if age < -300:
        return None, "timestamp is in the future"

    nonce = payload.get("nonce")
    if not nonce:
        return None, "no nonce"
    if _seen(nonce):
        return None, "replay: nonce already used"
    return payload, "ok"


def _seen(nonce: str) -> bool:
    """True if this nonce was used before. Records it either way."""
    try:
        seen = json.loads(NONCE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        seen = []
    if nonce in seen:
        return True
    seen.append(nonce)
    NONCE_FILE.parent.mkdir(parents=True, exist_ok=True)
    NONCE_FILE.write_text(json.dumps(seen[-NONCE_KEEP:]), encoding="utf-8")
    return False


def make_command(action: str, issue: str, **extra) -> str:
    """A signed, single-use, time-limited command string."""
    return sign({"action": action, "issue": issue, "ts": time.time(),
                 "nonce": secrets.token_urlsafe(12), **extra})


# Common typographic characters that have an honest ASCII spelling. Replacing
# these keeps a title readable; anything else is dropped rather than mangled.
_ASCII_SUBS = {"→": "->", "←": "<-", "—": "--", "–": "-", "…": "...",
               "’": "'", "‘": "'", "“": '"', "”": '"', "×": "x", "±": "+/-"}


def _ascii(s: str) -> str:
    """Header-safe text. HTTP headers are latin-1 and ntfy titles are headers."""
    for a, b in _ASCII_SUBS.items():
        s = s.replace(a, b)
    return s.encode("ascii", "ignore").decode("ascii")


def push(title: str, body: str, topic: str | None = None,
         actions: list[dict] | None = None, priority: str = "default",
         tags: str = "warning") -> bool:
    """Send a notification. Returns whether it went out.

    `actions` are ntfy action buttons: [{"label":..., "command":...}] becomes
    an http action that publishes the signed command to the command topic.
    """
    topic = topic or alert_topic()
    if not topic:
        return False
    # HTTP headers must be latin-1. A "→" in a title raised
    # UnicodeEncodeError inside the POST, push() caught it, returned False, and
    # the notification vanished -- the same silent nothing as having no
    # notification at all, which is the failure this module exists to prevent.
    # Sanitised here rather than at each call site: every caller writing a
    # title is one arrow away from the same bug.
    headers = {"Title": _ascii(title), "Priority": priority, "Tags": tags}
    if actions:
        # Two button shapes. `command` fires a signed HTTP publish the daemon
        # acts on; `url` just opens a page on the phone.
        #
        # A `url` button is how a TYPED instruction gets started at all: ntfy
        # has no text-input action -- its buttons are view, http and broadcast
        # -- so a notification can never itself carry a reply box. The nearest
        # thing is a button that opens the Ops page, which does have one and is
        # behind the pairing token.
        import base64
        cmd_topic = command_topic()
        parts = []
        for a in actions:
            if a.get("url"):
                parts.append(f"view, {a['label']}, {a['url']}, clear=true")
            elif a.get("command") and cmd_topic:
                # ntfy action syntax: http, <label>, <url>, method=POST,
                # body=<...>. Commas and semicolons inside the body would be
                # read as field separators, so the body is base64'd into a form
                # ntfy passes through untouched and the daemon decodes.
                b64 = base64.urlsafe_b64encode(
                    a["command"].encode("utf-8")).decode("ascii")
                parts.append(f"http, {a['label']}, {BASE}/{cmd_topic}, "
                             f"method=POST, body={b64}, clear=true")
        if parts:
            headers["Actions"] = "; ".join(parts)
    if actions and "Actions" in headers:
        headers["Actions"] = _ascii(headers["Actions"])
    try:
        from curl_cffi import requests as _rq
        # The BODY is UTF-8 and needs no sanitising -- only headers are
        # latin-1, so arrows and accents survive where they are actually read.
        r = _rq.post(f"{BASE}/{topic}", data=body.encode("utf-8"),
                     headers=headers, timeout=20)
        if not 200 <= r.status_code < 300:
            print(f"ntfy push rejected: HTTP {r.status_code} "
                  f"{(r.text or '')[:200]}")
            return False
        return True
    except Exception as e:  # noqa: BLE001 -- a failed alert must not raise
        print(f"ntfy push failed: {type(e).__name__}: {e}")
        return False


def ui_url(path: str = "/") -> str | None:
    """A link into the phone-reachable UI, or None if none is configured.

    The UI is phx/board_live, one LiveView at `/`; pick a tab with
    `/?tab=<name>` (coverage, performance, control, ...).

    Read from `ui_base_url` in config.local.json rather than derived, because
    the address a phone must use is not something this process can work out:
    behind `tailscale serve` the app binds 127.0.0.1 while the working link is
    https://<host>.<tailnet>.ts.net with no port.
    """
    base = (_load_local().get("ui_base_url") or "").rstrip("/")
    if not base:
        return None
    return f"{base}{path if path.startswith('/') else '/' + path}"


def commit_url(sha: str) -> str | None:
    """A tappable GitHub link to one commit's diff, or None.

    Derived from the `origin` remote rather than hardcoded, so a fork or a
    rename does not silently produce links to someone else's repository.
    Handles both the https and ssh remote forms.

    This is what makes an unattended commit reviewable from a phone: the
    notification says what changed and this shows the actual diff, which is
    the thing you need before deciding whether to keep it.
    """
    if not sha:
        return None
    import subprocess
    git = ROOT / ".tools" / "mingit" / "cmd" / "git.exe"
    try:
        out = subprocess.run([str(git) if git.exists() else "git",
                              "remote", "get-url", "origin"],
                             cwd=ROOT, capture_output=True, text=True,
                             timeout=30)
    except Exception:  # noqa: BLE001 -- a link is a nicety, never a failure
        return None
    url = (out.stdout or "").strip()
    if not url:
        return None
    if url.startswith("git@"):                  # git@github.com:owner/repo.git
        url = url.replace(":", "/", 1).replace("git@", "https://", 1)
    if url.endswith(".git"):
        url = url[:-4]
    if "github.com" not in url:
        return None
    return f"{url}/commit/{sha}"


def decode_body(raw: str) -> str:
    """Undo the base64 the action button carries. Passes plain text through."""
    import base64
    s = (raw or "").strip()
    try:
        pad = "=" * (-len(s) % 4)
        out = base64.urlsafe_b64decode(s + pad).decode("utf-8")
        if out.lstrip().startswith("{"):
            return out
    except Exception:  # noqa: BLE001
        pass
    return s
