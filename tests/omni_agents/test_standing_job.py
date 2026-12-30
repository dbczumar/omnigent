"""Who may set an Omni Agent's description, and what its prompt says about a standing job."""

from __future__ import annotations

import pytest

from omnigent.omni_agents.guidance import (
    DESCRIBE_TOOL_NAME,
    EMPTY_DESCRIPTION_NOTE,
    MANDATE_TOOL_NAME,
    empty_description_note,
    has_description,
)
from omnigent.omni_agents.mandate_edits import (
    TASK_DESCRIPTION_REFUSAL,
    TASK_NO_ACCESS_DESCRIPTION,
    TASK_NO_REQUESTER_DESCRIPTION,
    worker_description_refusal,
)
from omnigent.omni_agents.scope import ActingFor
from omnigent.omni_agents.tools import AgentDescribe
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ
from tests._helpers.omni_guidance import assert_lives_in


def test_a_session_that_is_not_a_worker_is_not_refused_here() -> None:
    assert worker_description_refusal(None) is None


def test_a_worker_with_no_single_requester_is_refused() -> None:
    assert worker_description_refusal(ActingFor(None, None)) == TASK_NO_REQUESTER_DESCRIPTION


def test_a_worker_whose_requester_has_no_access_is_refused() -> None:
    assert worker_description_refusal(ActingFor("ann", None)) == TASK_NO_ACCESS_DESCRIPTION


def test_a_worker_acting_for_a_viewer_is_refused() -> None:
    reason = worker_description_refusal(ActingFor("ann", LEVEL_READ))
    assert reason == TASK_DESCRIPTION_REFUSAL.format(role="a Viewer")


@pytest.mark.parametrize("level", [LEVEL_EDIT, LEVEL_MANAGE])
def test_a_worker_acting_for_an_editor_or_manager_may_set_the_description(level: int) -> None:
    assert worker_description_refusal(ActingFor("ann", level)) is None


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (None, False),
        ({}, False),
        ({"description": ""}, False),
        ({"description": "   "}, False),
        ({"description": None}, False),
        ({"description": "Triages alerts."}, True),
    ],
)
def test_an_empty_description_is_noted_in_the_prompt(block: dict | None, expected: bool) -> None:
    assert has_description(block) is expected


def test_the_standing_job_skill_limits_the_mandate_and_names_both_tools() -> None:
    assert_lives_in(
        "skill:omni-standing-jobs",
        f"`{DESCRIBE_TOOL_NAME}`",
        f"`{MANDATE_TOOL_NAME}`",
        "never widens",
    )


@pytest.mark.parametrize("bad", ["", "   ", "Triages alerts.\nAlso deploys.", "Triages\r\nalerts"])
def test_a_description_must_be_one_non_blank_line(bad: str) -> None:
    with pytest.raises(ValueError):
        AgentDescribe.model_validate({"description": bad})


def test_a_description_is_stored_trimmed() -> None:
    assert AgentDescribe.model_validate({"description": "  Triages alerts. "}).description == (
        "Triages alerts."
    )


def test_the_empty_note_is_shown_only_to_a_chat_that_may_describe() -> None:
    assert empty_description_note(None, may_describe=True) == EMPTY_DESCRIPTION_NOTE
    assert empty_description_note(None, may_describe=False) is None
    assert empty_description_note({"description": "Triages alerts."}, may_describe=True) is None
