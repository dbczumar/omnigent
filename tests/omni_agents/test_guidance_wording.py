"""What an Omni Agent's fixed guidance tells it about tasks."""

from __future__ import annotations

import re

import pytest

from omnigent.omni_agents.guidance import (
    OMNI_GUIDANCE,
    REQUESTER_STEPS_GUIDANCE,
    ROLE_OMNI_GUIDANCE,
)


@pytest.mark.parametrize(
    "guidance",
    [OMNI_GUIDANCE, ROLE_OMNI_GUIDANCE, REQUESTER_STEPS_GUIDANCE],
    ids=["front-desk", "role", "requester-steps"],
)
def test_guidance_calls_a_tasks_children_sub_tasks(guidance: str) -> None:
    # The agent repeats its guidance's words to people, who only ever see sub-tasks.
    assert re.search(r"milestone|\bbrief\b", guidance, re.IGNORECASE) is None


def test_a_clear_hand_off_starts_in_the_same_turn_with_its_assumptions() -> None:
    text = " ".join(OMNI_GUIDANCE.split())
    assert "recorded in the same turn, even with details open" in text
    assert "list those assumptions in `details`" in text
    assert "goes on the task's ticket as its ask once the task is recorded" in text
    assert "Never answer a hand-off with a list of questions in the chat." in text
