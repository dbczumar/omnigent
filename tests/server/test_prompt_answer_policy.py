"""Who may answer a prompt raised on an Omni Agents v2 agent."""

from __future__ import annotations

import pytest

from omnigent.server.auth import (
    LEVEL_COMMENT,
    LEVEL_EDIT,
    LEVEL_MANAGE,
    LEVEL_OWNER,
    LEVEL_READ,
)
from omnigent.server.prompt_answer_policy import (
    AgentRole,
    can_answer_prompt,
    normalize_user_id,
    role_for_level,
)

OWNER = "alice@example.com"
BOB = "bob@example.com"
CAROL = "carol@example.com"

ALL_ROLES = [AgentRole.OWNER, AgentRole.MANAGER, AgentRole.EDITOR, AgentRole.VIEWER]


@pytest.mark.parametrize(
    ("level", "role"),
    [
        (LEVEL_OWNER, AgentRole.OWNER),
        (LEVEL_MANAGE, AgentRole.MANAGER),
        (LEVEL_EDIT, AgentRole.EDITOR),
        (LEVEL_READ, AgentRole.VIEWER),
        (LEVEL_COMMENT, AgentRole.VIEWER),
        (None, None),
        (0, None),
        (99, None),
    ],
)
def test_stored_levels_map_to_roles_and_unknown_levels_grant_nothing(
    level: int | None, role: AgentRole | None
) -> None:
    assert role_for_level(level) is role


@pytest.mark.parametrize("role", [AgentRole.OWNER, AgentRole.MANAGER])
def test_owner_and_manager_answer_prompts_raised_for_others(role: AgentRole) -> None:
    assert can_answer_prompt(role, BOB, OWNER) is True


@pytest.mark.parametrize("role", [AgentRole.OWNER, AgentRole.MANAGER, AgentRole.EDITOR])
def test_any_editor_or_above_answers_their_own_prompt(role: AgentRole) -> None:
    assert can_answer_prompt(role, BOB, BOB) is True


def test_editor_cannot_answer_another_users_prompt() -> None:
    assert can_answer_prompt(AgentRole.EDITOR, CAROL, BOB) is False
    assert can_answer_prompt(AgentRole.EDITOR, OWNER, BOB) is False


def test_viewer_cannot_answer_own_prompt_or_others() -> None:
    assert can_answer_prompt(AgentRole.VIEWER, BOB, BOB) is False
    assert can_answer_prompt(AgentRole.VIEWER, OWNER, BOB) is False


@pytest.mark.parametrize("role", ALL_ROLES)
def test_empty_caller_never_answers(role: AgentRole) -> None:
    assert can_answer_prompt(role, OWNER, "") is False
    assert can_answer_prompt(role, "", "") is False


def test_prompt_with_unknown_owner_is_not_an_editors_own_prompt() -> None:
    assert can_answer_prompt(AgentRole.EDITOR, "", BOB) is False
    assert can_answer_prompt(AgentRole.OWNER, "", BOB) is True


@pytest.mark.parametrize(
    ("prompt_owner", "caller"),
    [
        (BOB, "Bob@Example.com"),
        (BOB, "  bob@example.com  "),
        ("Bob@Example.com", BOB),
    ],
)
def test_own_prompt_matches_regardless_of_case_and_whitespace(
    prompt_owner: str, caller: str
) -> None:
    assert can_answer_prompt(AgentRole.EDITOR, prompt_owner, caller) is True


def test_case_difference_cannot_make_another_users_prompt_an_editors() -> None:
    assert can_answer_prompt(AgentRole.EDITOR, OWNER, "Bob@Example.com") is False


def test_normalize_user_id_trims_and_lowercases() -> None:
    assert normalize_user_id("  Bob@Example.COM ") == "bob@example.com"
