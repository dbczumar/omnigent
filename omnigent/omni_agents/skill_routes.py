"""People's routes to an Omni Agent's skills, under ``/v1/omni-agents/{agent_id}``.

- ``GET /skills`` and ``GET /skills/{name}``: anyone with access to the agent.
- ``PUT /skills/{name}`` and ``DELETE /skills/{name}``: the agent's Managers only; an
  Editor or Viewer gets 403, and someone without access the same 404 as a missing
  agent. The agent changes skills with its own tools, never these routes.
- ``GET /skill-saves/{save_id}``: a held skill write and its answer, for its person only.
- ``POST /skill-saves/{save_id}``: that person's answer, ``{"choice": "everyone"|"discard"}``,
  only in person, so the model can never approve its own write.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Protocol

from fastapi import APIRouter, Request

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.skill_delivery import NoSystemSkills, SystemSkills
from omnigent.omni_agents.skills import (
    PendingSave,
    SkillChange,
    decide_save,
    delete_skill,
    read_save,
    read_skill,
    read_skills,
    refuse_reserved,
    skill_view,
    write_skill,
)
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_READ
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.routes.scheduled_task_permissions import request_from_agent

if TYPE_CHECKING:
    from omnigent.omni_agents.memory import DocStore
    from omnigent.server.auth import AuthProvider

MANAGERS_ONLY = (
    "Only this agent's Managers can change its skills. Teach the agent in your chat, "
    "or ask a Manager of the agent to make this change."
)


class SkillAccess(Protocol):
    """The agent reads the routes need."""

    @property
    def docs(self) -> DocStore: ...

    def agent_level(self, agent_id: str, user_id: str | None) -> int | None:
        """*user_id*'s level on the active agent; ``None`` when it isn't theirs to see."""
        ...


def _not_found(what: str = "Agent") -> OmnigentError:
    return OmnigentError(f"{what} not found", code=ErrorCode.NOT_FOUND)


def create_omni_skill_router(
    auth_provider: AuthProvider | None,
    access: SkillAccess,
    *,
    system: SystemSkills | None = None,
) -> APIRouter:
    """Build the skill routes; mount them under ``/v1``."""
    router = APIRouter(include_in_schema=False)
    reserved = (system or NoSystemSkills()).names()

    def caller(request: Request, agent_id: str, needed: int) -> tuple[str | None, int]:
        user_id = require_user(request, auth_provider)
        level = access.agent_level(agent_id, user_id)
        if level is None or level < LEVEL_READ:
            raise _not_found()
        if level < needed:
            raise OmnigentError(MANAGERS_ONLY, code=ErrorCode.FORBIDDEN)
        return user_id, level

    def in_person(request: Request, message: str) -> None:
        if request_from_agent(request):
            raise OmnigentError(message, code=ErrorCode.FORBIDDEN)

    @router.get("/omni-agents/{agent_id}/skills")
    async def list_agent_skills(request: Request, agent_id: str) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            caller(request, agent_id, LEVEL_READ)
            skills = read_skills(access.docs, agent_id)
            return {"object": "list", "data": [skill_view(skill) for skill in skills]}

        return await asyncio.to_thread(run)

    @router.get("/omni-agents/{agent_id}/skills/{name}")
    async def get_agent_skill(request: Request, agent_id: str, name: str) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            caller(request, agent_id, LEVEL_READ)
            skill = read_skill(access.docs, agent_id, name)
            if skill is None:
                raise _not_found("Skill")
            return skill_view(skill, full=True)

        return await asyncio.to_thread(run)

    @router.put("/omni-agents/{agent_id}/skills/{name}")
    async def put_agent_skill(request: Request, agent_id: str, name: str) -> dict[str, Any]:
        in_person(request, "The agent changes its skills with its own tools")
        body = await _json_body(request)
        if not isinstance(body, dict):
            raise OmnigentError("Send the skill as a JSON object", code=ErrorCode.INVALID_INPUT)

        def run() -> dict[str, Any]:
            user_id, _level = caller(request, agent_id, LEVEL_MANAGE)
            change = SkillChange.parse({**body, "name": name})
            refuse_reserved(change.name, reserved)
            skill, created = write_skill(access.docs, agent_id, change, by=user_id)
            return {"status": "created" if created else "updated", **skill_view(skill)}

        return await asyncio.to_thread(run)

    @router.delete("/omni-agents/{agent_id}/skills/{name}")
    async def delete_agent_skill(request: Request, agent_id: str, name: str) -> dict[str, Any]:
        in_person(request, "The agent changes its skills with its own tools")

        def run() -> dict[str, Any]:
            caller(request, agent_id, LEVEL_MANAGE)
            refuse_reserved(name, reserved)
            if not delete_skill(access.docs, agent_id, name):
                raise _not_found("Skill")
            return {"deleted": name}

        return await asyncio.to_thread(run)

    @router.get("/omni-agents/{agent_id}/skill-saves/{save_id}")
    async def read_skill_save(request: Request, agent_id: str, save_id: str) -> dict[str, Any]:
        in_person(request, "Only the person can answer this")

        def run() -> dict[str, Any]:
            user_id, _level = caller(request, agent_id, LEVEL_READ)
            pending = read_save(access.docs, agent_id, save_id)
            if pending is None or pending.person != user_id:
                raise _not_found("Save")
            return save_view(pending)

        return await asyncio.to_thread(run)

    @router.post("/omni-agents/{agent_id}/skill-saves/{save_id}")
    async def decide_skill_save(request: Request, agent_id: str, save_id: str) -> dict[str, Any]:
        in_person(request, "Only the person can answer this")
        body = await _json_body(request)
        choice = body.get("choice") if isinstance(body, dict) else None

        def run() -> dict[str, Any]:
            user_id, level = caller(request, agent_id, LEVEL_READ)
            status, skill = decide_save(
                access.docs,
                agent_id,
                save_id,
                person=user_id,
                choice=str(choice or ""),
                level=level,
            )
            if status in ("discarded", "undone"):
                from omnigent.omni_agents.auditor import TroubleSignal
                from omnigent.omni_agents.auditor_passes import record_trouble_signal

                signal = (
                    TroubleSignal.STOP_OR_UNDO
                    if status == "undone"
                    else TroubleSignal.NEEDLESS_CARD
                )
                verb = "undid" if status == "undone" else "discarded"
                record_trouble_signal(
                    agent_id,
                    signal,
                    detail=f"User {verb} skill save {save_id}",
                )
            return {"status": status, **(skill_view(skill) if skill is not None else {})}

        return await asyncio.to_thread(run)

    return router


def save_view(pending: PendingSave) -> dict[str, Any]:
    """What the person sees on a skill save card: held for OK, or saved with Undo."""
    change = pending.change
    files = change.files or {}
    return {
        "id": pending.id,
        "name": change.name,
        "action": "delete" if pending.delete else "save",
        "proactive": pending.proactive,
        "applied": pending.applied,
        "can_undo": pending.applied and pending.answered == "saved",
        "description": change.description,
        "instructions": change.instructions,
        "files": sorted(path for path, text in files.items() if text is not None),
        "removed_files": sorted(path for path, text in files.items() if text is None),
        **({"status": pending.answered} if pending.answered is not None else {}),
    }


async def _json_body(request: Request) -> Any:
    try:
        return await request.json()
    except ValueError as error:
        raise OmnigentError("Send a JSON body", code=ErrorCode.INVALID_INPUT) from error
