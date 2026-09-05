"""docs/FINDINGS.md cites functions. Those functions must still exist.

The document's own rule is that when a figure and its function disagree, the
function is right. That only works if the functions it names are real -- a
citation to something renamed away is worse than no citation, because it reads
as provenance while pointing nowhere.

Deliberately NOT asserting the numbers. They move as the archive grows, and a
test demanding 31,521 legs would fail every night for the right reason and be
deleted for the wrong one. What is pinned is that the document stays
recomputable.
"""

import pathlib
import re

import pytest

DOC = pathlib.Path(__file__).resolve().parents[1] / "docs" / "FINDINGS.md"


@pytest.fixture(scope="module")
def text():
    assert DOC.exists(), "docs/FINDINGS.md is missing"
    return DOC.read_text(encoding="utf-8")


# Every module::function the document points at, as (module path, attribute).
CITED = [
    ("shared.boardedge", "summary"),
    ("shared.boardedge", "required_edge"),
    ("shared.boardedge", "tier_prob"),
    ("shared.payoutaudit", "quote_distribution"),
    ("shared.payoutaudit", "corroboration"),
    ("shared.payoutaudit", "ev_band"),
    ("shared.payoutaudit", "reduction_evidence"),
    ("shared.payoutaudit", "flex_corroboration"),
    ("shared.payoutaudit", "demotions"),
    ("shared.correlations", "stats"),
    ("shared.correlations", "stability"),
    ("shared.correlations", "replicates"),
    ("shared.calibration", "coverage"),
    ("shared.perfstats", "verdict"),
    ("shared.perfstats", "reconcile"),
    ("shared.fairvalue", "method_sensitivity"),
]


@pytest.mark.parametrize("module,attr", CITED)
def test_every_cited_function_exists(module, attr):
    import importlib

    mod = importlib.import_module(module)
    assert hasattr(mod, attr), f"FINDINGS.md cites {module}::{attr}"


@pytest.mark.parametrize("view", ["v_tier_sides", "v_stat_edge"])
def test_every_cited_view_exists(view):
    from shared import db, views  # noqa: F401

    row = db.connect().execute(
        "SELECT 1 FROM sqlite_master WHERE type='view' AND name=?",
        (view,)).fetchone()
    assert row, f"FINDINGS.md cites view {view}"


@pytest.mark.parametrize("path", [
    "tests/test_query_examples.py",
    "tests/test_doctor_health.py",
    "tests/test_api_smoke.py",
    "tests/test_column_surfaces.py",
    "tests/test_calibration_tier.py",
    "tests/test_corroboration.py",
    "tests/test_payout_reachability.py",
])
def test_every_cited_guard_exists(path):
    """Section 8 lists a guard per failure mode. A missing one means the
    failure mode is unguarded while the document says it is not."""
    assert (DOC.parents[1] / path).exists(), f"FINDINGS.md cites {path}"


def test_the_doc_says_when_it_was_measured(text):
    """Undated figures are the folklore this document exists to prevent."""
    assert re.search(r"20\d\d-\d\d-\d\d", text), "no measurement date"
    assert "the function is right and this file is stale" in text


def test_the_doc_keeps_its_refusals(text):
    """The negative results are the load-bearing part.

    A summary that drifts toward only the encouraging findings is how this
    project would talk itself back into demons.
    """
    for claim in [
        "no stat deviates from a coin flip",
        "is *not* a bet",
        "not yet askable",
        "suggestive, far from established",
    ]:
        assert claim in text, f"FINDINGS.md no longer states: {claim}"
