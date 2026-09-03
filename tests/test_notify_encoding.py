"""Notification titles must survive being HTTP headers.

A "→" in a title raised UnicodeEncodeError inside the POST, push() caught it
and returned False, and the notification silently never arrived -- the same
outcome as having no notification at all, which is the failure this module
exists to prevent. It would have hit the 8AM coverage audit on its first real
run.
"""

import pytest

from shared.notify import _ascii


class TestHeaderSafety:
    @pytest.mark.parametrize("raw,expected", [
        ("Coverage 45.6% → 52.3%", "Coverage 45.6% -> 52.3%"),
        ("a — b", "a -- b"),
        ("a – b", "a - b"),
        ("done…", "done..."),
        ("it’s", "it's"),
        ("“quoted”", '"quoted"'),
        ("3 × 4", "3 x 4"),
        ("±5", "+/-5"),
    ])
    def test_typography_gets_an_honest_ascii_spelling(self, raw, expected):
        assert _ascii(raw) == expected

    @pytest.mark.parametrize("raw", [
        "Coverage 45.6% → 52.3%",
        "Jesús Luzardo hit",
        "Moisés Ballesteros",
        "日本語",
        "emoji 🎯 title",
    ])
    def test_the_result_is_always_latin_1_encodable(self, raw):
        """The actual contract: whatever goes in, the header must encode."""
        _ascii(raw).encode("latin-1")

    def test_unmappable_characters_are_dropped_not_mangled(self):
        """Better a shorter title than mojibake or a failed send."""
        assert _ascii("Luzardo") == "Luzardo"
        assert "?" not in _ascii("日本語 test")

    def test_plain_ascii_is_untouched(self):
        s = "Coverage 45.6% -> 52.3% [a1b2c3d]"
        assert _ascii(s) == s

    def test_it_handles_empty_input(self):
        assert _ascii("") == ""


class TestBodiesKeepTheirUnicode:
    """Only headers are latin-1. The body is UTF-8, so player names with
    accents must survive where they are actually read."""

    def test_the_sanitiser_is_not_applied_to_bodies(self):
        import inspect

        from shared import notify
        src = inspect.getsource(notify.push)
        # The body is encoded utf-8 and passed as data, never through _ascii.
        assert 'body.encode("utf-8")' in src
        assert "_ascii(body)" not in src
