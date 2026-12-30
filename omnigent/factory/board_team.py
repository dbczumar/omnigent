"""A board's team: the Omni Agents that do its kinds of work, one agent per kind.

A board records a member as the agent and the kind of work it does, a short lowercase
slug such as ``code-review``. Later work of that kind goes to the same agent through
the usual hand-off: a ticket filed on the member's board and placed under this board's
ticket. An agent's own board is assembled by its back office; a project's by its Lead.
The members live in the board's Factory settings, written one at a time under the
project's row lock, so two concurrent additions can't drop each other.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from omnigent.debug_logging import add_audit_attrs
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.access import FactoryCaller
    from omnigent.factory.runtime import FactoryRuntime

#: The settings key that holds the board's team.
TEAM_SETTING = "team"
#: Most members one board records.
TEAM_MAX_MEMBERS = 30
KIND_MAX_CHARS = 40
_KIND = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_ID_MAX_CHARS = 64

TEAM_LIST_TOOL_NAME = "team_list"
TEAM_ADD_TOOL_NAME = "team_add"
TEAM_REMOVE_TOOL_NAME = "team_remove"


class TeamList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str | None = Field(
        default=None,
        max_length=KIND_MAX_CHARS,
        description="Only the member for this kind of work.",
    )


class TeamAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=_ID_MAX_CHARS)
    kind: str = Field(
        min_length=1,
        max_length=KIND_MAX_CHARS,
        description='The kind of work it does, as a short lowercase slug such as "code-review".',
    )


class TeamRemove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=KIND_MAX_CHARS)


def validate_kind(value: str) -> str:
    """*value* as a kind slug, lowercased and trimmed.

    :raises OmnigentError: ``INVALID_INPUT`` unless it's lowercase words joined by hyphens.
    """
    kind = value.strip().lower()
    if len(kind) > KIND_MAX_CHARS or not _KIND.fullmatch(kind):
        raise OmnigentError(
            'A kind is a short lowercase slug such as "code-review"',
            code=ErrorCode.INVALID_INPUT,
        )
    return kind


def team_entries(settings: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The stored members in the order they were added; malformed entries are skipped."""
    stored = settings.get(TEAM_SETTING)
    if not isinstance(stored, list):
        return []
    entries = []
    seen: set[str] = set()
    for entry in stored:
        if not isinstance(entry, dict):
            continue
        kind, agent_id = entry.get("kind"), entry.get("agent_id")
        if not isinstance(kind, str) or not isinstance(agent_id, str) or kind in seen:
            continue
        seen.add(kind)
        entries.append({"kind": kind, "agent_id": agent_id, "added_at": entry.get("added_at")})
    return entries


def team_member_for(settings: Mapping[str, Any], kind: str) -> dict[str, Any] | None:
    """The member recorded for *kind*, or ``None``."""
    return next((entry for entry in team_entries(settings) if entry["kind"] == kind), None)


def _member_view(
    factory: FactoryRuntime, board: Project, entry: Mapping[str, Any]
) -> dict[str, Any]:
    """*entry* with its agent's current name, and whether this board can hand it work."""
    from omnigent.factory.project_settings import factory_settings
    from omnigent.server.omni_agents import OmniAgent

    project = factory.project(entry["agent_id"], refresh_gate=False)
    agent = OmniAgent.from_project(project) if project is not None else None
    view: dict[str, Any] = {
        "object": "project.team_member",
        "kind": entry["kind"],
        "agent_id": entry["agent_id"],
        "added_at": entry.get("added_at"),
        "name": None,
        "description": None,
        "available": False,
        "can_file": False,
    }
    if agent is None or agent.deleted is not None:
        return view
    level = factory.project_level(agent.project, board.user_id) or 0
    if level == 0:
        # The board's owner can't see it any more, so neither may the board.
        return view
    readers = factory_settings(agent.project.config).get("board_readers") or []
    view.update(
        name=agent.name,
        description=agent.description,
        available=True,
        can_file=board.id in readers and level >= LEVEL_EDIT,
    )
    return view


def list_team(
    factory: FactoryRuntime, caller: FactoryCaller, *, kind: str | None = None
) -> dict[str, Any]:
    """The board's members, or only *kind*'s, each with its agent's name."""
    from omnigent.factory.project_settings import factory_settings

    board = caller.project
    entries = team_entries(factory_settings(board.config))
    if kind is not None:
        wanted = validate_kind(kind)
        entries = [entry for entry in entries if entry["kind"] == wanted]
    return {"object": "list", "data": [_member_view(factory, board, e) for e in entries]}


def _require_team_editor(factory: FactoryRuntime, caller: FactoryCaller, action: str) -> None:
    if caller.level < LEVEL_MANAGE:
        raise OmnigentError(
            f"{action} needs Manager access to the project", code=ErrorCode.FORBIDDEN
        )
    factory.require_coordination(caller.source_session_id, action)


def _require_usable_agent(factory: FactoryRuntime, board: Project, agent_id: str) -> None:
    """Refuse unless *agent_id* is an Omni Agent the board's owner can use, other than itself."""
    from omnigent.server.omni_agents import OmniAgent

    missing = OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    if agent_id == board.id:
        raise OmnigentError(
            "A board can't list its own agent on its team", code=ErrorCode.INVALID_INPUT
        )
    project = factory.project(agent_id, refresh_gate=False)
    agent = OmniAgent.from_project(project) if project is not None else None
    if agent is None or agent.deleted is not None:
        raise missing
    if not factory.project_level(agent.project, board.user_id):
        raise missing


def add_team_member(
    factory: FactoryRuntime, caller: FactoryCaller, agent_id: str, kind: str
) -> dict[str, Any]:
    """Record *agent_id* for *kind*; when *kind* already has a member, keep that one.

    Returns the member work of *kind* goes to, with ``recorded`` false when it was
    already there, so the caller hands the work to that member instead.
    """
    from omnigent.factory.access import not_found
    from omnigent.factory.project_settings import factory_settings

    _require_team_editor(factory, caller, "Adding to the team")
    kind = validate_kind(kind)
    board = caller.project
    _require_usable_agent(factory, board, agent_id)
    project, recorded = factory.settings.set_team_member(
        board.id,
        kind,
        agent_id,
        actor_user_id=caller.principal_id,
        actor_level=caller.level,
    )
    if project is None:
        raise not_found()
    entry = team_member_for(factory_settings(project.config), kind)
    if entry is None:
        raise not_found()
    add_audit_attrs(
        factory_tool=TEAM_ADD_TOOL_NAME, team_kind=kind, team_agent_id=entry["agent_id"]
    )
    return {**_member_view(factory, project, entry), "recorded": recorded}


def remove_team_member(
    factory: FactoryRuntime, caller: FactoryCaller, kind: str
) -> dict[str, Any]:
    """Take *kind*'s member off the team; its board and tickets stay as they are."""
    from omnigent.factory.access import not_found

    _require_team_editor(factory, caller, "Removing from the team")
    kind = validate_kind(kind)
    project, removed = factory.settings.set_team_member(
        caller.project.id,
        kind,
        None,
        actor_user_id=caller.principal_id,
        actor_level=caller.level,
    )
    if project is None:
        raise not_found()
    add_audit_attrs(factory_tool=TEAM_REMOVE_TOOL_NAME, team_kind=kind)
    return {"object": "project.team_member", "kind": kind, "removed": removed}


def board_team_section(pick: str) -> str:
    """How a board's coordinator assembles its team and routes work to it; *pick* says
    where it finds or makes an agent when a kind has no member yet."""
    return f"""\
### This board's team
Work a specialist does (such as code review) goes to an Omni Agent on this board's team,
one per kind of work, named by a short slug such as `code-review`. Before handing off
work of a kind, check `omnigent_factory__{TEAM_LIST_TOOL_NAME}` with that kind and give
it to the member listed.
When none is, {pick}; then record it with `omnigent_factory__{TEAM_ADD_TOOL_NAME}`, so
later work of that kind goes to the same agent.
Hand a member work by filing it on its board with `omnigent_factory__project_ticket_file`,
then placing that ticket under yours with `omnigent_factory__ticket_child_place`. Roles
are for coordinating and this board's own process steps."""
