"""Which payout constants reach a live path, and which only look like they do.

Iterations 15-17 chased numbers in use that nothing had checked. This is the
mirror image: numbers that ARE unchecked but reach nothing, and therefore read
as the system's beliefs while influencing no decision.

That is not harmless. A reader -- including a future me, at the top of the next
iteration -- sees FLEX_MULT sitting beside POWER_MULT in payouts.py and
concludes the system prices flex entries. It does not. And
CORRELATED_3PICK_MULT = 5.5 reads as an active rule about how correlation is
priced, when `correlated_entry` is FALSE on all 60 placed entries and two
identically composed 3-picks were quoted 6.00x and 5.50x.

These tests pin the reachability facts. If someone wires the optimizer up, they
fail -- which is the point: twelve unverified numbers would become live prices,
and the failure forces that to be a decision rather than a side effect.
"""

import importlib
import pkgutil

import pytest

from batch_pickem import payouts
from shared import accountstore, payoutaudit  # noqa: F401


ROOT_PACKAGES = ("shared", "run", "prediction", "batch_pickem")


def importers_of(module_suffix: str) -> set[str]:
    """Modules whose SOURCE mentions importing the given module.

    Matched on WORD BOUNDARIES. Plain substrings were wrong in a way that took
    a new module to expose: `import ev` is a substring of `import eventlog`,
    so adding `from shared import eventlog` anywhere made this report that the
    flex-aware pricer had become reachable. A guard that fires on an unrelated
    change is a guard people start ignoring.
    """
    import pathlib
    import re

    m = re.escape(module_suffix)
    pattern = re.compile(
        rf"(?:^|\s)import\s+{m}\b"          # import ev
        rf"|from\s+\w+\.{m}\s+import\b"     # from batch_pickem.ev import ...
        rf"|from\s+\.{m}\s+import\b"        # from .ev import ...
        rf"|import\s+[\w.]*[,\s]{m}\b",     # from shared import a, ev
        re.M)

    root = pathlib.Path(__file__).resolve().parents[1]
    found = set()
    for pkg in ROOT_PACKAGES:
        for path in (root / pkg).glob("*.py"):
            if path.stem == module_suffix:
                continue
            src = path.read_text(encoding="utf-8", errors="ignore")
            if pattern.search(src):
                found.add(f"{pkg}.{path.stem}")
    return found


# ------------------------------------------------------------- reachability

def test_the_matcher_does_not_fire_on_a_longer_name():
    """`import ev` is a substring of `import eventlog`.

    This exact false positive fired the moment shared/metrics.py gained
    `from shared import eventlog`, reporting that the dead flex pricer had
    become reachable. The guard must answer for the module it was asked
    about.
    """
    users = importers_of("ev")
    assert "shared.metrics" not in users, (
        "matched `import eventlog` as `import ev`")
    assert "shared.eventlog" not in users


def test_the_optimizer_is_still_unreached():
    """If this fails, someone built the next stage.

    Good -- but FLEX_MULT then becomes twelve live prices with no observed
    entry behind any of them. Read payoutaudit.flex_corroboration() before
    deleting this test.
    """
    users = importers_of("optimize")
    assert not users, (
        f"optimize is now imported by {sorted(users)} -- FLEX_MULT becomes "
        f"live pricing. See payoutaudit.flex_corroboration().")


def test_the_flex_aware_ev_module_is_only_reached_through_the_optimizer():
    """batch_pickem.ev is the only flex-aware pricer.

    The live pages use pushes.entry_ev, which is a different function with the
    same name and is power-only. Confusing the two is how a flex table could
    quietly start pricing something.
    """
    users = importers_of("ev")
    assert users <= {"batch_pickem.optimize"}, (
        f"batch_pickem.ev is now used by {sorted(users - {'batch_pickem.optimize'})}")


def test_the_live_pages_use_the_power_only_pricer():
    from batch_pickem import pushes

    assert hasattr(pushes, "entry_ev")
    # Two functions, same name, different modules. The signature is the tell:
    # the live one takes legs and a correlation lift, not an entry_type.
    import inspect

    params = list(inspect.signature(pushes.entry_ev).parameters)
    assert "entry_type" not in params
    assert "correlation_lift" in params


# ---------------------------------------------------------- dead constants

@pytest.mark.parametrize("name", ["CORRELATED_3PICK_MULT", "VALID_SIZES"])
def test_a_dead_constant_is_labelled_as_dead(name):
    """A bare constant beside POWER_MULT reads as an active rule."""
    import pathlib

    src = pathlib.Path(payouts.__file__).read_text(encoding="utf-8")
    line = next(l for l in src.splitlines()
                if l.startswith(f"{name} ") or l.startswith(f"{name}:"))
    assert "unreferenced" in line.lower(), (
        f"{name} is unused but not labelled so on its own line")


def test_flex_mult_says_it_reaches_nothing():
    import pathlib

    src = pathlib.Path(payouts.__file__).read_text(encoding="utf-8")
    block = src.split("FLEX_MULT")[0]
    assert "REACHED BY NOTHING LIVE" in block
    assert "NEVER OBSERVED" in block


# ------------------------------------------------------- flex corroboration

def test_no_flex_entry_has_ever_been_placed():
    from tests.test_payoutaudit import entry

    accountstore.record_entries([
        entry(f"e{i}", 3, [[6.0], [3.0, 0, 0], [1.5, 0, 0]]) for i in range(5)])
    c = payoutaudit.flex_corroboration()
    assert c["corroborated"] is False
    assert c["flex_entries"] == 0
    assert c["entries"] == 5
    assert "no flex entry" in c["why"]


def test_a_flex_entry_would_be_recognised():
    from tests.test_payoutaudit import entry

    e = entry("f", 5, [[10.0], [2.0, 0, 0], [0.4, 0, 0]])
    e["attributes"]["game_mode"] = "flex"
    accountstore.record_entries([e])
    c = payoutaudit.flex_corroboration()
    assert c["corroborated"] is True and c["flex_entries"] == 1


def test_protection_is_not_mistaken_for_flex():
    """A protected ladder pays on more than one outcome per rung, like flex.

    It is not flex, and counting it as corroboration would invent evidence for
    twelve numbers out of a different product.
    """
    from tests.test_payoutaudit import entry

    accountstore.record_entries([
        entry("p", 3, [[4.0, 1.0, 0.0], [3.25, 0, 0], [1.5, 0, 0]],
              protection=True)])
    c = payoutaudit.flex_corroboration()
    assert c["multi_payout_ladders"] == 1     # it is visible...
    assert c["corroborated"] is False         # ...and still not flex
    assert "pick_protection rather than flex" in c["why"]
