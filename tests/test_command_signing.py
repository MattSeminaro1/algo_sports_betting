"""Command signing -- a mistake here is a security hole.

`shared.notify` guards a PUBLIC ntfy topic that triggers code changes and
pushes to main. (The UI token tests that shared this file went with
shared/lanauth.py and the Python UI, 2026-09-16; the Elixir app gates its
agent instructions on Tailscale identity instead.)
"""

import json
import time

import pytest

from shared import notify


# A SECURITY TEST THAT ONLY RUNS ON ONE MACHINE IS NOT MUCH OF A TEST.
#
# These read `ntfy_command_secret` out of config.local.json, which is
# gitignored because it holds API keys -- so on a clean checkout every one of
# them errored with "no ntfy_command_secret in config.local.json" rather than
# checking anything. Found by standing the suite up the way CI would.
#
# The properties here are about HMAC over canonical JSON; they do not care
# which secret, only that signer and verifier share one. Supplying a fixed
# test secret makes them hermetic AND keeps the real one out of the assertions.
_TEST_SECRET = "test-secret-not-the-real-one"


@pytest.fixture(autouse=True)
def _fixed_secret(monkeypatch):
    monkeypatch.setattr(notify, "_load_local",
                        lambda: {"ntfy_command_secret": _TEST_SECRET})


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
