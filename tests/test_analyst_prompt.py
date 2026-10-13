"""The analyst had two copies of its own brief, and neither gave it its lessons.

`run_analyst.cmd` runs `python -m agents.analyst`, not `python -m agents run
analyst`, so that module assembled its own system prompt by hand. Measured
2026-10-12, before this was collapsed to one definition:

  * the REGISTRY's goal had seven standing questions, 3,118 characters; the
    module's had five, 1,075. "WHAT DATA IS MISSING THAT WOULD CHANGE A
    DECISION?" had never been asked on the path that runs daily.
  * the MODULE's briefing was the richer one -- 1,012 characters against 403 --
    because it restated HOUSE_RULES inline, a second copy of the four measured
    failures that was free to drift from the original.
  * NEITHER PATH GAVE THE ANALYST ITS LESSONS. agents/grader.py held 1,709
    characters of them, including the capture-failure false positive that
    runner._system's docstring calls "the only part of this that has
    demonstrably worked". The agent it worked on could not read it.

So the drift was in both directions at once, which is why neither file could
simply be deleted in favour of the other.
"""

import agents.analyst as analyst
from agents import runner
from agents.registry import AGENTS, HOUSE_RULES


def test_the_questions_come_from_the_registry():
    """One definition, so an improvement to either reaches the daily run."""
    assert analyst._standing_questions() == AGENTS["analyst"].goal.strip()


def test_the_briefing_is_the_same_assembly_every_other_agent_gets():
    assert analyst._briefing() == runner.system_prompt(AGENTS["analyst"])


def test_the_scheduled_analyst_gets_the_house_rules():
    """It used to carry its own paraphrase of them, free to drift."""
    brief = analyst._briefing()

    assert HOUSE_RULES.splitlines()[0] in brief
    # The specific measured failures, not just the header: these are what make
    # the agent sceptical rather than generically careful.
    assert "WORST-quality book" in brief
    assert "r = 0.027" in brief


def test_the_scheduled_analyst_gets_its_own_lessons():
    """THE ONE MECHANISM HERE THAT HAS DEMONSTRABLY WORKED, and it was wired to
    a path the analyst does not run on. A lesson it cannot read cannot correct
    it."""
    from agents import grader

    learned = grader.lessons("analyst").strip()
    if not learned:                     # a fresh checkout has none yet
        return

    brief = analyst._briefing()

    assert "WHERE YOU HAVE BEEN WRONG BEFORE" in brief
    assert learned[:120] in brief, "the lessons are named but not included"


def test_the_module_keeps_no_second_copy_of_either():
    """The failure mode was two definitions, so the guard is that there is one.

    Asserted on the module's namespace rather than its source: a constant is
    what drifts, and a function that reads the registry cannot.
    """
    assert not hasattr(analyst, "STANDING_QUESTIONS")
    assert not hasattr(analyst, "BRIEFING")


def test_the_timing_question_reaches_the_daily_run():
    """Asked for on 2026-10-12: both recommenders now cap at 24 hours, so the
    open question is where inside that day the board is best priced."""
    q = analyst._standing_questions()

    assert "BEST TIME" in q
    assert "commence_time" in q and "board_seen_ts" in q, \
        "the question does not say which columns answer it"


def test_the_timing_question_demands_a_split_half_and_names_the_trap():
    """HOUSE_RULES records that a "best time to bet" analysis in this archive
    already found a clear signal that vanished under a split-half test. The
    18-hour bucket's 56.2% on 44 distinct games is the live example."""
    q = analyst._standing_questions()

    assert "split-half" in q or "split the games in half" in q
    assert "DISTINCT GAMES" in q
    assert "FORTY-FOUR" in q, \
        "the question does not warn that the apparent signal is 44 games"
