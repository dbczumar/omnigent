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
    factory: FactoryRuntime, board: Project, entry: Mapping[str, Any], viewer: str | None
) -> dict[str, Any]:
    """*entry* with whether this board can hand it work, and the agent's name when
    *viewer* may see that agent; otherwise only the kind of work is shown."""
    from omnigent.factory.project_settings import factory_settings
    from omnigent.server.omni_agents import OmniAgent

    project = factory.project(entry["agent_id"], refresh_gate=False)
    agent = OmniAgent.from_project(project) if project is not None else None
    view: dict[str, Any] = {
        "object": "project.team_member",
        "kind": entry["kind"],
        "agent_id": None,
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
    view.update(available=True, can_file=board.id in readers and level >= LEVEL_EDIT)
    if viewer == board.user_id or factory.project_level(agent.project, viewer):
        view.update(agent_id=agent.id, name=agent.name, description=agent.description)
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
    return {
        "object": "list",
        "data": [_member_view(factory, board, e, caller.user_id) for e in entries],
    }


def _require_team_editor(factory: FactoryRuntime, caller: FactoryCaller, action: str) -> None:
    """A Manager, or from a session only the board's live Lead or its back office."""
    if caller.level < LEVEL_MANAGE:
        raise OmnigentError(
            f"{action} needs Manager access to the project", code=ErrorCode.FORBIDDEN
        )
    factory.require_coordination(caller.source_session_id, action)
    if caller.source_session_id is None:
        return
    if not _coordinates(factory, caller.project, caller.source_session_id):
        raise OmnigentError(
            f"{action} is for the project's Lead or its back office", code=ErrorCode.FORBIDDEN
        )
    # It acts for the turn's person, who needs the access the route needs.
    asker = caller.user_id or caller.project.user_id
    if (factory.project_level(caller.project, asker) or 0) < LEVEL_MANAGE:
        raise OmnigentError(
            f"{action} needs Manager access to the project", code=ErrorCode.FORBIDDEN
        )


def _coordinates(factory: FactoryRuntime, board: Project, session_id: str) -> bool:
    """Whether *session_id* is *board*'s live Lead, or its back office on one of its tasks."""
    from omnigent.factory.board_reads import back_office_task
    from omnigent.factory.identity_store import LEAD_IDENTITY_UUID

    source = factory.session_conversation(session_id)
    if source is None or source.project_id != board.id:
        return False
    if back_office_task(factory, board, source) is not None:
        return True
    lead = factory.identities.get_identity(board.id, LEAD_IDENTITY_UUID)
    return (
        lead is not None
        and factory.session_identity(source.id, board.id) == LEAD_IDENTITY_UUID
        and factory.project_session(board, source.id) is not None
        and factory.live_identity_session(board, lead) is not None
    )


def _usable_agent(factory: FactoryRuntime, board: Project, agent_id: str) -> str:
    """*agent_id*'s canonical id, when it's an Omni Agent the board's owner can use other
    than the board's own."""
    from omnigent.server.omni_agents import OmniAgent
    from omnigent.util.uuid import parse_uuid

    missing = OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    canonical = parse_uuid(agent_id)
    if canonical is None:
        raise missing
    if canonical == board.id:
        raise OmnigentError(
            "A board can't list its own agent on its team", code=ErrorCode.INVALID_INPUT
        )
    project = factory.project(canonical, refresh_gate=False)
    agent = OmniAgent.from_project(project) if project is not None else None
    if agent is None or agent.deleted is not None:
        raise missing
    if not factory.project_level(agent.project, board.user_id):
        raise missing
    return canonical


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
    agent_id = _usable_agent(factory, board, agent_id)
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
    return {**_member_view(factory, project, entry, caller.user_id), "recorded": recorded}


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


#: The Lead's bullet in its guidance's "The team" section: where a specialist's work goes.
LEAD_TEAM_BULLET = f"""\
- Work for a specialist any board might ask for (such as deploys or translation) goes to an Omni
  Agent on this project's team, one per kind of work, named by a short slug such as
  `deploys`. Check `omnigent_factory__{TEAM_LIST_TOOL_NAME}` with that kind; when no member is
  listed, pick an agent with `omnigent_factory__project_agent_list` and record it with
  `omnigent_factory__{TEAM_ADD_TOOL_NAME}`. Assemble the team this way for the kinds of
  work the project needs when it starts. File the work on the member's board with
  `omnigent_factory__project_ticket_file`, then place it under your ticket with
  `omnigent_factory__ticket_child_place`. Reviewing this project's own changes stays
  with its Reviewer role and review stage, below.
"""

#: The same bullet on an agent's own board, where its back office keeps the team.
AGENT_BOARD_LEAD_TEAM_BULLET = """\
- Work for a specialist any board might ask for goes to an Omni Agent on this agent's
  team, which its back office keeps: file that work for the back office.
"""
