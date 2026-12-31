"""Product text never asks an agent to invent limits on its own work.

A new agent once read "what you never do" in its starting-rules field and wrote
"never acknowledge or escalate a page without the owner's OK" into its instructions,
mandate and automations when the person said only "Run my on-call". The text that shapes
what an agent saves asks for a limit only when the person stated one, and says the app's
own approval rules apply without being written down.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import omnigent.omni_agents.system_skills as _system_skills
from omnigent.omni_agents.tools import AgentCreate, AgentIntroduce
from tests.omni_agents.test_no_rank_rules_in_product_text import (
    _PACKAGE_ROOT,
    _prompt_files,
    _string_literals,
)

_GAP = r"[-\s]+"

#: Phrasing that asks the agent to supply restrictions of its own.
_INVITED_LIMITS = re.compile(
    rf"(?i:what{_GAP}(?:you|it){_GAP}never{_GAP}do(?:es)?|what{_GAP}(?:you|it){_GAP}must"
    rf"{_GAP}not{_GAP}do|add{_GAP}(?:sensible|safe|default){_GAP}(?:limits|guardrails)"
    rf"|(?:include|add){_GAP}guardrails)"
)

_STANDING_JOBS = Path(_system_skills.__file__).parent / "omni-standing-jobs" / "SKILL.md"


def invited_limits_in(text: str) -> list[str]:
    return [" ".join(match.group(0).split()) for match in _INVITED_LIMITS.finditer(text)]


def test_the_pattern_catches_an_invitation_and_spares_a_stated_limit() -> None:
    assert invited_limits_in("what you do, how, and what you\nnever do") == ["what you never do"]
    assert invited_limits_in("Its mandate: what it does, and what it never does.") == [
        "what it never does"
    ]
    assert invited_limits_in("Add sensible guardrails to each automation.") == [
        "Add sensible guardrails"
    ]
    assert invited_limits_in("A limit only when the person stated it, in their words.") == []
    assert invited_limits_in("A watch never outlives its situation.") == []


def test_no_shipped_string_or_prompt_file_invites_unstated_limits() -> None:
    found = [
        f"{path.relative_to(_PACKAGE_ROOT)}:{line}: {phrase}"
        for path in sorted(_PACKAGE_ROOT.rglob("*.py"))
        for line, text in _string_literals(path)
        for phrase in invited_limits_in(text)
    ]
    for path, text in _prompt_files():
        for match in _INVITED_LIMITS.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            found.append(f"{path.relative_to(_PACKAGE_ROOT)}:{line}: {match.group(0)!r}")
    assert found == [], (
        "Product text must not ask an agent for limits the person didn't state:\n"
        + "\n".join(found)
    )


@pytest.mark.parametrize("model", [AgentIntroduce, AgentCreate])
def test_starting_rules_keep_a_stated_limit_and_add_none(model: type) -> None:
    help_text = model.model_json_schema()["properties"]["instructions"]["description"]
    assert "only when the person stated it, in their words" in help_text
    assert "the app's own approval rules apply without being written here" in help_text
    # A review or final-call step it picked itself was saved as the person's rule.
    assert "a step where they review or make the final call" in help_text
    assert "a step you'd only suggest is never saved here: you may offer it" in help_text
    # Offered only in the reply, it was still stated as fact: "You'll make the final call".
    assert "in your reply as a question, never state it as how you'll work" in help_text


def test_a_standing_job_saves_only_what_the_person_said() -> None:
    text = _STANDING_JOBS.read_text(encoding="utf-8")
    assert "Save the job as the person gave it." in text
    assert "a limit only when they stated it, in their words" in text
    assert 'Never add a "never …" or "without their OK" rule of your own' in text
    assert "or a step where they review, approve or make the final call" in text
    assert (
        "(you may offer one in the chat as a question; never save it or state it as how "
        "you'll work)" in text
    )
    assert "Don't promise such a limit in the chat either." in text


def test_a_hand_off_states_no_review_step_the_person_never_asked_for() -> None:
    # A first reply recorded the grading job and still told the person "You'll make the final
    # call on every grade", a step they never asked for.
    text = (Path(_system_skills.__file__).parent / "omni-hand-off" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "The task's details and your reply carry only the steps the person asked for." in text
    assert (
        'may be offered as a question ("Want to see a few first?"), never stated as the plan.'
        in text
    )
    assert '"I\'ll draft it for you to approve first"' in text
    assert '"I\'ll do a few so you can check them"' in text


def test_recording_a_task_states_no_check_step_the_person_never_asked_for() -> None:
    # With the hand-off skill loaded, a first reply still said "You'll check my draft grades
    # and make the final call before anything goes to students" right after recording it.
    from omnigent.omni_agents.tools import _SCHEMA

    description = " ".join(str(_SCHEMA["description"]).split())
    assert (
        "The task and your reply hold only the steps the person asked for: a check or "
        "final-call step they didn't ask for" in description
    )
    assert "is a question you may ask, never stated as the plan." in description
