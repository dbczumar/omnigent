"""Routes for a person's own agents.

- ``POST /v1/omni-agents/{agent_id}/activate`` gets an agent's project ready for
  sessions. Opening an agent calls it before filing the first session into the agent's
  project, so the session launches with Omni's guidance, the mandate and the board tools.
- ``POST /v1/omni-agents/{agent_id}/tasks/{task_id}/share`` shares one of its tasks.
  Factory shares whole boards, so the task becomes a project first (see
  :mod:`omnigent.omni_agents.task_projects`) and the share is on that project.

Only the agent's owner, in person, may call them; anyone else gets the same 404 as a
missing agent.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.activation import ensure_agent_active
from omnigent.server.auth import LEVEL_MANAGE, AuthProvider, canonical_grantee_id
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.routes.scheduled_task_permissions import request_from_agent

if TYPE_CHECKING:
    from omnigent.entities import Project

_logger = logging.getLogger(__name__)
# Lead briefs a share started; held so they run to the end.
_BRIEF_TASKS: set[asyncio.Task[None]] = set()


class TaskShare(BaseModel):
    """Whom to share a task with, at which level of its project."""

    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    level: str = "editor"


def create_omni_activation_router(auth_provider: AuthProvider | None) -> APIRouter:
    """Build the activation route; mount it under ``/v1``."""
    router = APIRouter(include_in_schema=False)

    @router.post("/omni-agents/{agent_id}/activate")
    async def activate_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = require_user(request, auth_provider)
        if request_from_agent(request):
            # Like Factory's own opt-in, turning a board on is the owner's, in person.
            raise OmnigentError("Only a person can activate an agent", code=ErrorCode.FORBIDDEN)
        factory = getattr(request.app.state, "factory", None)
        if factory is None:
            raise OmnigentError(
                "Omni Agents need Factory on this server", code=ErrorCode.FORBIDDEN
            )
        project = await asyncio.to_thread(
            ensure_agent_active,
            factory,
            agent_id,
            user_id,
            host_store=getattr(request.app.state, "host_store", None),
        )
        return {"object": "omni_agent.activation", "id": project.id, "active": True}

    @router.post("/omni-agents/{agent_id}/tasks/{task_id}/share")
    async def share_task(
        request: Request, agent_id: str, task_id: str, body: TaskShare
    ) -> dict[str, Any]:
        from omnigent.factory.access import FactoryCaller
        from omnigent.factory.module import SHARE_LEVELS, _manager_warning
        from omnigent.omni_agents.task_projects import (
            brief_project_lead,
            scale_up,
            scale_up_view,
        )
        from omnigent.server.routes.sessions import announce_projects_changed
        from omnigent.server.session_sharing import is_reserved_grantee

        user_id = require_user(request, auth_provider)
        if request_from_agent(request):
            # Sharing exposes the work, so it's the person's call, never an agent's.
            raise OmnigentError("Only a person can share a task", code=ErrorCode.FORBIDDEN)
        level = SHARE_LEVELS.get(body.level)
        if level is None:
            raise OmnigentError("Unknown project share level", code=ErrorCode.INVALID_INPUT)
        grantee = canonical_grantee_id(auth_provider, body.user_id)
        if is_reserved_grantee(grantee) or grantee == user_id:
            raise OmnigentError("Name a person to share with", code=ErrorCode.INVALID_INPUT)
        factory = getattr(request.app.state, "factory", None)
        if factory is None or not factory.enabled_for(user_id):
            raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)

        made = False
        scaled: Project | None = None

        def share() -> dict[str, Any]:
            nonlocal made, scaled
            board = factory.project(agent_id, refresh_gate=False)
            if board is None or board.user_id != user_id or agent_block(board.config) is None:
                raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
            caller = FactoryCaller(user_id, board, LEVEL_MANAGE)
            project, made = scale_up(factory, caller, task_id)
            scaled = project
            factory.grant_project(project, grantee, level, actor=user_id)
            shared = {**scale_up_view(project, made), "user_id": grantee, "level": body.level}
            if level == LEVEL_MANAGE and (warning := _manager_warning(project)):
                shared["warning"] = warning
            return shared

        try:
            shared = await asyncio.to_thread(share)
        finally:
            # A project made before a failed grant still shows in the owner's nav.
            if made:
                announce_projects_changed(user_id)
        if made and scaled is not None:
            # Briefing may wait for a host; the share is done, so it doesn't hold the reply.
            project = scaled

            async def brief() -> None:
                try:
                    await brief_project_lead(
                        request.app, factory, project, handoff=None, made=True
                    )
                except Exception:
                    _logger.warning("Couldn't brief the lead of %s", project.id, exc_info=True)

            task = asyncio.get_running_loop().create_task(brief())
            _BRIEF_TASKS.add(task)
            task.add_done_callback(_BRIEF_TASKS.discard)
        return shared

    return router
