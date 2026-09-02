"""Auth and command signing -- the two places a mistake is a security hole.

`shared.notify` guards a PUBLIC ntfy topic that triggers code changes and
pushes to main. `shared.lanauth` decides whether the UI asks for a token at
all. Neither has a failure that is merely inconvenient.
"""

import json
import time

import pytest

from shared import lanauth, notify


class TestAuthFollowsExposure:
    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
    def test_loopback_needs_no_token(self, host):
        assert lanauth.is_loopback(host)
        assert not lanauth.Auth(host).enabled

    @pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.158",
                                      "100.106.50.113"])
    def test_any_reachable_bind_turns_auth_on(self, host):
        assert not lanauth.is_loopback(host)
        assert lanauth.Auth(host).enabled

    def test_auth_can_be_FORCED_on_behind_a_proxy(self):
        """The tailscale serve case, and the reason --auth exists.

        serve terminates TLS on the tailnet and forwards to 127.0.0.1, so the
        bind looks private while every device on the tailnet can reach the
        page. Inferring auth from the bind address would switch it off on the
        one setup that is remotely reachable.
        """
        assert lanauth.Auth("127.0.0.1", enabled=True).enabled

    def test_auth_can_be_forced_off(self):
        assert not lanauth.Auth("0.0.0.0", enabled=False).enabled


class TestTokenComparison:
    def test_the_right_token_is_accepted(self):
        a = lanauth.Auth("0.0.0.0")
        assert a.valid(a.token)

    @pytest.mark.parametrize("bad", ["", None, "wrong", "x"])
    def test_wrong_tokens_are_refused(self, bad):
        assert not lanauth.Auth("0.0.0.0").valid(bad)

    def test_a_prefix_of_the_token_is_not_enough(self):
        a = lanauth.Auth("0.0.0.0")
        assert not a.valid(a.token[:-1])
        assert not a.valid(a.token + "x")

    def test_disabled_auth_accepts_anything(self):
        assert lanauth.Auth("127.0.0.1").valid(None)


class TestCookie:
    def test_the_cookie_is_httponly_and_samesite_strict(self):
        """HttpOnly: no page script needs it, so it should not be reachable
        from JS. SameSite=Strict: another site must not be able to make the
        browser fire an authenticated POST at the credit-spending endpoint."""
        h = lanauth.Auth("0.0.0.0").cookie_header()
        assert "HttpOnly" in h
        assert "SameSite=Strict" in h

    def test_the_token_is_read_back_out_of_a_cookie_header(self):
        a = lanauth.Auth("0.0.0.0")
        header = f"other=1; {lanauth.COOKIE}={a.token}; another=2"
        assert a.cookie_token(header) == a.token

    def test_a_header_without_our_cookie_yields_nothing(self):
        a = lanauth.Auth("0.0.0.0")
        assert a.cookie_token("other=1; another=2") is None
        assert a.cookie_token(None) is None


class TestPairingUrl:
    def test_base_url_wins_so_the_qr_matches_what_the_phone_uses(self):
        a = lanauth.Auth("127.0.0.1", enabled=True,
                         base_url="https://host.tail1234.ts.net")
        url = a.url(8789, path="/ops")
        assert url.startswith("https://host.tail1234.ts.net/ops?t=")
        assert ":8789" not in url          # serve is on 443

    def test_without_a_base_url_it_falls_back_to_an_addressable_host(self):
        url = lanauth.Auth("0.0.0.0").url(8789)
        assert url.startswith("http://") and ":8789" in url


class TestCommandSigning:
    """A public topic carrying signed messages. Each property below is the
    only thing standing between a guessed topic name and a push to main."""

    def test_a_fresh_command_verifies(self):
        p, why = notify.verify(notify.make_command("rerun", "x", target="settle"))
        assert p is not None and why == "ok"
        assert p["action"] == "rerun" and p["target"] == "settle"

    def test_a_command_cannot_be_replayed(self):
        cmd = notify.make_command("rerun", "x", target="settle")
        assert notify.verify(cmd)[0] is not None
        p, why = notify.verify(cmd)
        assert p is None and "replay" in why

    def test_tampering_with_the_payload_breaks_the_signature(self):
        env = json.loads(notify.make_command("rerun", "x", target="settle"))
        env["payload"]["target"] = "scan"
        p, why = notify.verify(json.dumps(env))
        assert p is None and why == "bad signature"

    def test_an_unsigned_command_is_refused(self):
        p, why = notify.verify('{"payload":{"action":"rerun"},"sig":"nope"}')
        assert p is None

    def test_garbage_is_refused_rather_than_raising(self):
        for junk in ["", "not json", "[]", '{"no":"sig"}']:
            p, why = notify.verify(junk)
            assert p is None and why

    def test_an_expired_command_is_refused(self):
        old = notify.sign({"action": "rerun", "issue": "x", "target": "settle",
                           "ts": time.time() - notify.MAX_AGE_S - 60,
                           "nonce": "expiry-test"})
        p, why = notify.verify(old)
        assert p is None and "expired" in why

    def test_a_future_dated_command_is_refused(self):
        """Otherwise a far-future timestamp would never expire."""
        fut = notify.sign({"action": "rerun", "issue": "x", "target": "settle",
                           "ts": time.time() + 86400, "nonce": "future-test"})
        p, why = notify.verify(fut)
        assert p is None

    def test_a_command_signed_with_a_different_secret_is_refused(self):
        cmd = notify.sign({"action": "rerun", "issue": "x", "target": "settle",
                           "ts": time.time(), "nonce": "other-secret-test"},
                          secret=b"not-the-real-secret")
        p, why = notify.verify(cmd)
        assert p is None and why == "bad signature"

    def test_base64_action_bodies_round_trip(self):
        """ntfy action buttons carry the command base64'd, because commas and
        semicolons in the payload would be read as field separators."""
        import base64
        cmd = notify.make_command("revert", "x", sha="abc123")
        wire = base64.urlsafe_b64encode(cmd.encode()).decode()
        assert notify.decode_body(wire) == cmd

    def test_plain_text_passes_through_undecoded(self):
        assert notify.decode_body('{"payload":{}}') == '{"payload":{}}'
