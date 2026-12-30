"""People's routes to an Omni Agent's skills, under ``/v1/omni-agents/{agent_id}``.

- ``GET /skills`` and ``GET /skills/{name}``: anyone with access to the agent.
- ``PUT /skills/{name}`` and ``DELETE /skills/{name}``: the agent's Managers only;
  an Editor or Viewer gets 403, and someone without access the same 404 as a
  missing agent. The agent itself changes skills with its tools, not these routes.
- ``GET /skill-saves/{save_id}``: the skill write, and how it was answered, for its person;
  to anyone else, the agent included, it doesn't exist.
- ``POST /skill-saves/{save_id}``: a person's answer to a skill write from their own
  chat, or from a task they asked for, ``{"choice": "everyone"|"discard"}``. Only that
  person, in person.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.automations import agent_level, read_agent_project
from omnigent.omni_agents.skill_tools import skill_view
from omnigent.omni_agents.skills import (
    PendingSave,
    SkillChange,
    decide_save,
    delete_skill,
    read_save,
    read_skill,
    read_skills,
    write_skill,
)
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_READ, AuthProvider
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.routes.scheduled_task_permissions import request_from_agent

MANAGERS_ONLY = (
    "Only this agent's Managers can change its skills. Teach the agent in your chat, "
    "or ask a Manager of the agent to make this change."
)


def _not_found() -> OmnigentError:
    return OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)


def create_omni_skill_router(auth_provider: AuthProvider | None) -> APIRouter:
    """Build the skill routes; mount them under ``/v1``."""
    router = APIRouter(include_in_schema=False)

    def _caller(request: Request, agent_id: str, level: int) -> tuple[Any, Any, str | None]:
        user_id = require_user(request, auth_provider)
        factory = getattr(request.app.state, "factory", None)
        if factory is None:
            raise _not_found()
        try:
            project = read_agent_project(factory, agent_id, owner=user_id)
        except OmnigentError:
            raise _not_found() from None
        if project is None:
            raise _not_found()
        held = agent_level(factory, project, user_id)
        if held is None or held < LEVEL_READ:
            raise _not_found()
        if held < level:
            raise OmnigentError(MANAGERS_ONLY, code=ErrorCode.FORBIDDEN)
        return factory, project, user_id

    def _person(request: Request) -> None:
        if request_from_agent(request):
            raise OmnigentError(
                "The agent changes its skills with its own tools", code=ErrorCode.FORBIDDEN
            )

    @router.get("/omni-agents/{agent_id}/skills")
    async def list_agent_skills(request: Request, agent_id: str) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            factory, project, _user = _caller(request, agent_id, LEVEL_READ)
            skills = read_skills(factory, project.id)
            return {"object": "list", "data": [skill_view(skill) for skill in skills]}

        return await asyncio.to_thread(run)

    @router.get("/omni-agents/{agent_id}/skills/{name}")
    async def get_agent_skill(request: Request, agent_id: str, name: str) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            factory, project, _user = _caller(request, agent_id, LEVEL_READ)
            skill = read_skill(factory, project.id, name)
            if skill is None:
                raise OmnigentError("Skill not found", code=ErrorCode.NOT_FOUND)
            return skill_view(skill, full=True)

        return await asyncio.to_thread(run)

    @router.put("/omni-agents/{agent_id}/skills/{name}")
    async def put_agent_skill(request: Request, agent_id: str, name: str) -> dict[str, Any]:
        _person(request)
        body = await _json_body(request)
        if not isinstance(body, dict):
            raise OmnigentError("Send the skill as a JSON object", code=ErrorCode.INVALID_INPUT)

        def run() -> dict[str, Any]:
            factory, project, user_id = _caller(request, agent_id, LEVEL_MANAGE)
            change = SkillChange.parse({**body, "name": name})
            skill, created = write_skill(factory, project.id, change, by=user_id)
            return {"status": "created" if created else "updated", **skill_view(skill)}

        return await asyncio.to_thread(run)

    @router.delete("/omni-agents/{agent_id}/skills/{name}")
    async def delete_agent_skill(request: Request, agent_id: str, name: str) -> dict[str, Any]:
        _person(request)

        def run() -> dict[str, Any]:
            factory, project, _user = _caller(request, agent_id, LEVEL_MANAGE)
            if not delete_skill(factory, project.id, name):
                raise OmnigentError("Skill not found", code=ErrorCode.NOT_FOUND)
            return {"deleted": name}

        return await asyncio.to_thread(run)

    @router.get("/omni-agents/{agent_id}/skill-saves/{save_id}")
    async def read_skill_save(request: Request, agent_id: str, save_id: str) -> dict[str, Any]:
        if request_from_agent(request):
            raise OmnigentError("Only the person can answer this", code=ErrorCode.FORBIDDEN)

        def run() -> dict[str, Any]:
            factory, project, user_id = _caller(request, agent_id, LEVEL_READ)
            pending = read_save(factory, project.id, save_id)
            if pending is None or pending.person != user_id:
                raise OmnigentError("Save not found", code=ErrorCode.NOT_FOUND)
            return _save_view(pending)

        return await asyncio.to_thread(run)

    @router.post("/omni-agents/{agent_id}/skill-saves/{save_id}")
    async def decide_skill_save(request: Request, agent_id: str, save_id: str) -> dict[str, Any]:
        if request_from_agent(request):
            raise OmnigentError("Only the person can answer this", code=ErrorCode.FORBIDDEN)
        body = await _json_body(request)
        choice = body.get("choice") if isinstance(body, dict) else None

        def run() -> dict[str, Any]:
            factory, project, user_id = _caller(request, agent_id, LEVEL_READ)
            status, skill = decide_save(
                factory,
                project.id,
                save_id,
                person=user_id,
                choice=str(choice or ""),
                level=agent_level(factory, project, user_id),
            )
            return {"status": status, **(skill_view(skill) if skill is not None else {})}

        return await asyncio.to_thread(run)

    return router


def _save_view(pending: PendingSave) -> dict[str, Any]:
    """What the person is asked to share: the change as the agent wrote it."""
    change = pending.change
    files = change.files or {}
    return {
        "id": pending.id,
        "name": change.name,
        "action": "delete" if pending.delete else "save",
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
