"""``POST /v1/omni-agents/{agent_id}/activate``: get an agent's project ready for sessions.

Opening an agent calls it before filing the first session into the agent's project,
so the session launches with Omni's guidance, the mandate and the board tools. Only
the agent's owner may call it; anyone else gets the same 404 as a missing agent.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.activation import ensure_agent_active
from omnigent.server.auth import AuthProvider
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.routes.scheduled_task_permissions import request_from_agent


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

    return router
