"""Who may answer a prompt raised on an agent.

Pure functions over explicit roles and user ids. Nothing here reads a store or a request,
so the rule can be tested on its own and is called from the elicitation routes.
"""

from __future__ import annotations

from enum import StrEnum

from omnigent.server.auth import (
    LEVEL_COMMENT,
    LEVEL_EDIT,
    LEVEL_MANAGE,
    LEVEL_OWNER,
    LEVEL_READ,
)


class AgentRole(StrEnum):
    """A caller's role on one agent, from most to least privileged."""

    OWNER = "owner"
    MANAGER = "manager"
    EDITOR = "editor"
    VIEWER = "viewer"


def role_for_level(level: int | None) -> AgentRole | None:
    """Map a session permission level to the agent role it grants.

    :param level: A stored level such as ``LEVEL_EDIT``, or ``None`` for no grant.
    :returns: The matching role, or ``None`` when the level grants no access. Comment
        access maps to ``VIEWER`` because a commenter cannot answer prompts either.
    """
    if level is None:
        return None
    if level == LEVEL_OWNER:
        return AgentRole.OWNER
    if level == LEVEL_MANAGE:
        return AgentRole.MANAGER
    if level == LEVEL_EDIT:
        return AgentRole.EDITOR
    if level in (LEVEL_READ, LEVEL_COMMENT):
        return AgentRole.VIEWER
    return None


def normalize_user_id(user_id: str) -> str:
    """Return the form user ids are compared in.

    Case and surrounding whitespace do not make a different person, so ``" Bob "`` and
    ``"bob"`` name the same user when deciding whether a prompt is their own.

    :param user_id: A user id as authenticated, e.g. ``"bob@example.com"``.
    :returns: The trimmed, lowercased id.
    """
    return user_id.strip().lower()


def can_answer_prompt(role: AgentRole, prompt_owner_user_id: str, caller_user_id: str) -> bool:
    """Whether a caller may answer a permission or question prompt.

    An editor answers a prompt raised for themselves, in place, without a manager.
    Owners and managers answer prompts raised for anyone else. Editors cannot answer
    another user's prompt, and viewers cannot answer any prompt.

    :param role: The caller's role on the agent.
    :param prompt_owner_user_id: The user the prompt was raised for. An empty id never
        matches, so a prompt with no known owner is answerable only by owners and managers.
    :param caller_user_id: The user trying to answer.
    :returns: ``True`` when the answer is allowed.
    """
    caller = normalize_user_id(caller_user_id)
    if role is AgentRole.VIEWER or not caller:
        return False
    if caller == normalize_user_id(prompt_owner_user_id):
        return True
    return role in (AgentRole.OWNER, AgentRole.MANAGER)


__all__ = [
    "AgentRole",
    "can_answer_prompt",
    "normalize_user_id",
    "role_for_level",
]
