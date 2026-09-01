"""Token auth for the local web UI, shaped around scanning a QR code.

WHY THIS EXISTS
---------------
The UI binds 127.0.0.1 today, which is its own access control: only this
machine can reach it. Serving it to a phone means binding a LAN address, and at
that moment the page stops being private. What it shows is not a dashboard of
public numbers -- it is open positions, computed edges, and (next) deposit and
withdrawal history. Anything on the network, guest wifi included, could read
it. Worse, `/api/refresh_all` is a POST that spends ParlayAPI credits, so a
stranger with the URL can empty the quota.

So exposure and authentication are wired together: `enabled` follows the bind
address rather than a flag someone has to remember. Binding a non-loopback
address turns auth on.

THE QR CODE IS THE HANDSHAKE
----------------------------
The token rides in the URL the QR encodes, so scanning the code -- the thing
you wanted to do anyway -- is what authenticates the phone. No password to
type on a phone keyboard, and no shared secret to remember.

A token in a URL does leak: into browser history, into autocomplete, into any
Referer header sent later. So it is accepted from the query string exactly
once, immediately swapped for a cookie and redirected away. After that first
hop the URL is clean.

THE TOKEN PERSISTS
------------------
Written to a file and reused. A token regenerated per start would mean
re-scanning after every restart, and restarts are about to become routine --
the point of the quote store was that a container rebuild costs nothing. A
stable token keeps the phone connected across them. `rotate()` invalidates
every device when that is what you actually want.

WHAT THIS IS NOT
----------------
It is one bearer token over plain HTTP on a LAN. It stops a housemate, a guest
and an idle port scan; it is not proof against someone who can read traffic on
your network. For access from outside the LAN, use Tailscale rather than
forwarding a port -- that gets you a real encrypted tunnel and device identity
instead of this.
"""

from __future__ import annotations

import ipaddress
import secrets
import socket
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN_PATH = ROOT / "data" / ".ui_token"
COOKIE = "algo_ui"
# 30 days: long enough that a phone stays paired across restarts and slate
# changes, short enough that a lost device eventually falls off.
COOKIE_MAX_AGE = 30 * 24 * 3600


def is_loopback(host: str) -> bool:
    """True for addresses only this machine can reach."""
    if not host or host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def lan_ip() -> str | None:
    """This machine's address on the LAN, or None if it cannot be determined.

    Opens a UDP socket toward a public address and reads back which local
    interface the routing table chose. UDP connect sends no packet, so this
    touches the network not at all -- it just asks the OS which way out it
    would take. Beats gethostbyname(gethostname()), which returns 127.0.0.1 on
    many machines and the wrong interface on multi-homed ones.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


class Auth:
    def __init__(self, host: str, enabled: bool | None = None,
                 token: str | None = None, base_url: str | None = None):
        # An explicit public base URL, for when the address a phone must use is
        # not the address this process is bound to. `tailscale serve` is the
        # case that needs it: it terminates TLS on the tailnet and forwards to
        # 127.0.0.1, so the working link is https://<host>.<tailnet>.ts.net
        # with no port, and a QR encoding the LAN IP would be unscannable
        # nonsense from outside the house.
        self.base_url = (base_url or "").rstrip("/") or None
        # Exposure implies authentication. Deriving this from the bind address
        # rather than a separate flag means the safe thing happens without
        # anyone remembering to ask for it.
        self.enabled = (not is_loopback(host)) if enabled is None else enabled
        self.token = token or self._load_or_create()

    def _load_or_create(self) -> str:
        try:
            t = TOKEN_PATH.read_text(encoding="utf-8").strip()
            if t:
                return t
        except OSError:
            pass
        return self.rotate()

    def rotate(self) -> str:
        """Mint a new token, invalidating every paired device."""
        t = secrets.token_urlsafe(32)
        TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_PATH.write_text(t, encoding="utf-8")
        self.token = t
        return t

    def valid(self, supplied: str | None) -> bool:
        """Constant-time comparison, so a wrong token leaks no prefix."""
        if not self.enabled:
            return True
        if not supplied:
            return False
        return secrets.compare_digest(supplied, self.token)

    def cookie_token(self, header: str | None) -> str | None:
        if not header:
            return None
        for part in header.split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return None

    def cookie_header(self) -> str:
        # HttpOnly: no page script ever needs to read this, and not exposing it
        # to JS removes a whole class of leak. SameSite=Strict: another site
        # cannot make the browser fire an authenticated POST at /api/refresh
        # and spend credits. Not Secure -- this is plain HTTP on a LAN, and
        # setting it would stop the cookie being sent at all.
        return (f"{COOKIE}={self.token}; Path=/; Max-Age={COOKIE_MAX_AGE}; "
                f"HttpOnly; SameSite=Strict")

    def url(self, port: int, host: str | None = None, path: str = "/") -> str:
        if self.base_url:
            return f"{self.base_url}{path}?t={self.token}"
        ip = host or lan_ip() or "127.0.0.1"
        return f"http://{ip}:{port}{path}?t={self.token}"


def qr_lines(text: str) -> list[str]:
    """The URL as a QR code, as terminal lines. Empty list if segno is absent.

    Half-block characters, so the code is square and small enough to fit a
    terminal -- a full-block QR is twice as tall and usually scrolls, and a QR
    that does not fit on screen cannot be scanned.
    """
    try:
        import io

        import segno
    except ImportError:
        return []
    buf = io.StringIO()
    segno.make(text, error="m").terminal(out=buf, compact=True, border=2)
    return buf.getvalue().rstrip("\n").split("\n")


def qr_svg(text: str, scale: int = 5) -> str | None:
    """The URL as an inline SVG QR, or None if segno is absent.

    Inline rather than a linked image: the page must not fetch it from a second
    URL, because that URL would then be an unauthenticated endpoint serving the
    token as a picture.

    Always black on white, never themed. Scanners expect dark modules on a
    light ground, and a light-on-dark QR fails to decode on many of them -- so
    this one keeps its own white plate whatever the page around it is doing.
    """
    try:
        import io

        import segno
    except ImportError:
        return None
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="svg", scale=scale, border=2,
                                     dark="#000000", light="#ffffff",
                                     xmldecl=False, svgns=True)
    return buf.getvalue().decode("utf-8")


def banner(port: int, host: str, auth: "Auth") -> str:
    """What to print at startup: where to point a browser, and the QR."""
    out = []
    if not auth.enabled:
        out.append(f"slip monitor -> http://{host}:{port}")
        if is_loopback(host):
            out.append("  local only. --host 0.0.0.0 to reach it from a phone.")
        else:
            out.append("  !! AUTH DISABLED on a non-loopback bind: anything on "
                       "this network can read your positions and spend credits.")
        return "\n".join(out)

    if auth.base_url:
        out.append(f"slip monitor -> {auth.base_url}")
        out.append(f"  (bound to {host}:{port}; reachable at the address above)")
    else:
        out.append(f"slip monitor -> http://{lan_ip() or host}:{port}")
    out.append("  scan to pair a phone (the code carries the token):")
    out.append("")
    lines = qr_lines(auth.url(port))
    if lines:
        out.extend("  " + ln for ln in lines)
    else:
        out.append("  (pip install segno for a scannable code)")
    out.append("")
    out.append(f"  or open: {auth.url(port)}")
    out.append(f"  token stored in {TOKEN_PATH.relative_to(ROOT)} — "
               f"same code after a restart. Rotate with --rotate-token.")
    return "\n".join(out)
