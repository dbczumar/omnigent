"""What an Omni Agent's fixed guidance tells it about tasks."""

from __future__ import annotations

import re

import pytest

from omnigent.omni_agents.guidance import (
    KEEP_GOING_GUIDANCE,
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


@pytest.mark.parametrize(
    "guidance", [OMNI_GUIDANCE, ROLE_OMNI_GUIDANCE], ids=["front-desk", "role"]
)
def test_every_session_takes_the_clear_next_step_instead_of_offering_it(guidance: str) -> None:
    assert KEEP_GOING_GUIDANCE in guidance
    text = " ".join(KEEP_GOING_GUIDANCE.split())
    assert "When the next step is clear, take it and say in one line what you did." in text
    assert "retrying once or twice a step that failed for a passing reason" in text
    assert "within your rules and the rest of this guidance" in text
    assert 'Don\'t end a turn with "Should I…?" or "Do you want me to…?"' in text
    # A refusal is a decision, not a failure to retry or route around.
    assert "a declined approval, a denied permission or a blocked call" in text
    assert "Don't retry it, and don't get the same result another way." in text
    # Consistent with the front desk's "try another way" for its own board's edits.
    assert "A comment on the ticket in place of a refused board edit is fine" in text
    assert "Ask only when the answer would change the result" in text
    assert "the question goes on its ticket as its ask" in text


def test_guidance_answers_and_edits_from_the_board() -> None:
    _, _, board = OMNI_GUIDANCE.partition("### Working from the board")
    board = " ".join(board.partition("###")[0].split())
    assert "Look it up" in board and "never say you can't see it without trying" in board
    assert "Never point the person to the Tasks tab" in board
    assert "never name tools, ids, labels" in board
    assert "you make yourself on its ticket" in board
    _, _, never_block = OMNI_GUIDANCE.partition("### Never block the chat")
    never_block = " ".join(never_block.partition("###")[0].split())
    assert "Lookups and edits on your own board" in never_block
    assert "try another way" in never_block
    assert "Never hand the edit back to the person" in never_block


def test_an_automation_request_is_set_up_in_the_chat_not_handed_off() -> None:
    _, _, modes = OMNI_GUIDANCE.partition("### Pick a mode for every request")
    modes = " ".join(modes.partition("###")[0].split())
    assert "a request for an automation" in modes
    assert "is a small job" in modes
    assert (
        "Set it up in this chat, in the same turn, with `sys_scheduled_task_create`; "
        "don't hand it off or record a task for it." in modes
    )
    # It comes before the catch-all, so "when unsure, hand it off" doesn't win.
    assert modes.index("a request for an automation") < modes.index("When unsure, hand it off.")


def test_a_reject_reads_as_the_persons_choice() -> None:
    text = " ".join(KEEP_GOING_GUIDANCE.split())
    assert "A person's Reject on an approval card is their own choice." in text
    assert "Don't offer it again, and don't put it down to settings" in text
