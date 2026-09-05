"""The range picker must govern what sits directly beneath it.

/api/performance answers the range correctly -- 7d reports $355 of deposits
where 90d reports $925. The control was never broken. But iterations 2-6 added
nine cards of whole-archive analysis and put them ABOVE the money cards, so
clicking 7d/30d/90d changed nothing in the visible part of the page and the
buttons read as dead.

A control whose effect is 22,000 characters below it is a broken control,
whatever the network tab says.
"""

import pytest

from shared import accountstore, db


def txn(tid, kind, cents, created, ts):
    with db.write_lock:
        db.connect().execute(
            """INSERT OR REPLACE INTO transactions(
                 txn_id, kind, amount_cents, created_at, ts, ingest_ts)
               VALUES(?,?,?,?,?,0)""", (tid, kind, cents, created, ts))
        db.connect().commit()


@pytest.fixture()
def ledger():
    """Deposits at 2 days old and at 60 days old, so windows differ."""
    import time

    now = time.time()
    for i in range(3):
        txn(f"recent{i}", "deposit", 1000,
            "2026-09-03T12:00:00Z", now - 2 * 86400)
    for i in range(5):
        txn(f"old{i}", "deposit", 2000,
            "2026-07-20T12:00:00Z", now - 60 * 86400)
    return now


# --------------------------------------------------------- the server half

def test_the_window_actually_narrows(ledger):
    wide = accountstore.performance("90d")
    tight = accountstore.performance("7d")
    assert tight["deposits_cents"] < wide["deposits_cents"]
    assert tight["n_deposits"] == 3
    assert wide["n_deposits"] == 8


def test_the_response_echoes_the_range_it_used(ledger):
    for rng in ("7d", "30d", "90d"):
        assert accountstore.performance(rng)["range"] == rng


def test_every_offered_range_is_answerable(ledger):
    """A chip the server cannot honour would silently show the default."""
    for key in accountstore.RANGES:
        out = accountstore.performance(key)
        assert out["range"] == key
        assert "deposits_cents" in out


# ----------------------------------------------------------- the page half

def js():
    import pathlib

    return (pathlib.Path(__file__).resolve().parents[1] / "prediction"
            / "static" / "perf.js").read_text(encoding="utf-8")


def test_the_range_dependent_cards_render_before_the_whole_history_ones():
    """Order is the whole fix. `insights` must be appended AFTER the money
    cards, not before them."""
    src = js()
    money = src.index('card("Money in and out"')
    whole = src.index("const whole = insights(d.insights)")
    assert money < whole, (
        "the whole-archive insights are rendered above the range-dependent "
        "money cards again -- the chips will look dead")


def test_the_page_says_which_half_ignores_the_range():
    """A section that silently ignores the control above it reads as a bug."""
    src = js()
    assert "Whole history below" in src
    assert "do not apply" in src


def test_insights_is_not_also_rendered_at_the_top():
    """Rendered twice would put it back above the money cards."""
    src = js()
    assert src.count("insights(d.insights)") == 1
