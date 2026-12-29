"""REST API for Omni Agents (``/v1/omni-agents``).

``/v1/agents`` is the harness-bundle catalog, so agents people chat with live here.
See :mod:`omnigent.server.omni_agents` for how an agent and its threads are stored.
Every handler scopes to the caller: their own agents, and the agents others shared
with them through the agent's project shares. Reading an agent needs a Viewer's
level, chatting with it an Editor's, and changing it (name, description and
instructions) a Manager's, who acts as its owner. Each person, owner or not, has
their own thread with it, which only they and the agent's Managers can open.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.activation import ensure_agent_active
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ, AuthProvider
from omnigent.server.omni_agents import (
    OMNI_BUILTIN,
    OmniAgent,
    OmniAgentService,
    OmniAgentThreads,
    creation_announcement,
    shared_agent,
    shared_agent_projects,
)
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.routes.sessions import announce_projects_changed
from omnigent.stores.conversation_store import ConversationStore
from omnigent.stores.permission_store import PermissionStore


class CreateOmniAgentRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    instructions: str | None = Field(default=None, max_length=16_000)
    #: The caller's agent that is making this one (agents creating agents).
    created_by: str | None = Field(default=None, min_length=1, max_length=64)


class UpdateOmniAgentRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    instructions: str | None = Field(default=None, max_length=16_000)


class ClaimThreadRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=64)


def _not_found() -> OmnigentError:
    return OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)


#: What each level lets someone do with an agent shared with them, for refusals.
_NEEDS = {LEVEL_EDIT: "an Editor can chat with it", LEVEL_MANAGE: "a Manager can change it"}


def create_omni_agents_router(
    service: OmniAgentService,
    *,
    auth_provider: AuthProvider | None,
    conversation_store: ConversationStore,
    permission_store: PermissionStore | None,
) -> APIRouter:
    """Build the ``/omni-agents`` router; mount it under ``/v1``."""
    router = APIRouter(include_in_schema=False)
    threads = OmniAgentThreads(conversation_store, permission_store)

    def require_owned(user_id: str | None, agent_id: str) -> OmniAgent:
        agent = service.get(user_id, agent_id)
        if agent is None:
            raise _not_found()
        return agent

    def require_agent(
        request: Request, user_id: str | None, agent_id: str, *, min_level: int = LEVEL_READ
    ) -> OmniAgent:
        """The caller's own agent, or one shared with them at *min_level* or above."""
        agent = service.get(user_id, agent_id)
        if agent is not None:
            return agent
        factory = getattr(request.app.state, "factory", None)
        for project, level in shared_agent_projects(factory, user_id, [agent_id]):
            if (found := shared_agent(project, level)) is None:
                continue
            if level < min_level:
                raise OmnigentError(
                    f"Only {_NEEDS.get(min_level, 'its owner')}", code=ErrorCode.FORBIDDEN
                )
            return found
        raise _not_found()

    def list_agents(request: Request, user_id: str | None) -> list[OmniAgent]:
        own = service.list(user_id)
        listed = {agent.id for agent in own}
        factory = getattr(request.app.state, "factory", None)
        shared = [
            agent
            for project, level in shared_agent_projects(factory, user_id)
            if (agent := shared_agent(project, level)) is not None and agent.id not in listed
        ]
        shared.sort(key=lambda agent: (agent.project.name.casefold(), agent.id))
        return [*own, *shared]

    @router.get("/omni-agents")
    async def list_omni_agents(request: Request) -> dict[str, Any]:
        """The caller's agents, Omni first; then those shared with them, by name.

        Creates Omni on first use.
        """
        user_id = require_user(request, auth_provider)
        agents = await asyncio.to_thread(list_agents, request, user_id)
        return {"object": "list", "data": [agent.to_response() for agent in agents]}

    @router.post("/omni-agents")
    async def create_omni_agent(request: Request, body: CreateOmniAgentRequest) -> dict[str, Any]:
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(
            lambda: service.create(
                user_id,
                name=body.name,
                description=body.description,
                instructions=body.instructions,
                created_by=body.created_by,
            )
        )
        announce_projects_changed(user_id)
        response = agent.to_response()
        if agent.created_by is not None:
            creator = await asyncio.to_thread(require_owned, user_id, agent.created_by)
            response["announcement"] = creation_announcement(agent, creator)
        return response

    @router.get("/omni-agents/{agent_id}")
    async def get_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(require_agent, request, user_id, agent_id)
        return agent.to_response()

    @router.patch("/omni-agents/{agent_id}")
    async def update_omni_agent(
        request: Request, agent_id: str, body: UpdateOmniAgentRequest
    ) -> dict[str, Any]:
        user_id = require_user(request, auth_provider)

        def update() -> OmniAgent | None:
            # A Manager changes a shared agent the way its owner would.
            current = require_agent(request, user_id, agent_id, min_level=LEVEL_MANAGE)
            updated = service.update(
                current.project.user_id,
                current.id,
                name=body.name,
                description=body.description,
                instructions=body.instructions,
            )
            return replace(updated, access=current.access) if updated is not None else None

        agent = await asyncio.to_thread(update)
        if agent is None:
            raise _not_found()
        announce_projects_changed(user_id)
        if agent.project.user_id != user_id:
            announce_projects_changed(agent.project.user_id)
        return agent.to_response()

    @router.post("/omni-agents/{agent_id}/promote")
    async def promote_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """Move an agent another agent made to the top level of the caller's nav."""
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(service.promote, user_id, agent_id)
        if agent is None:
            raise _not_found()
        return agent.to_response()

    @router.post("/omni-agents/omni/reset")
    async def reset_omni(request: Request) -> dict[str, Any]:
        """Archive the caller's Omni thread and restore Omni's defaults; Omni stays."""
        user_id = require_user(request, auth_provider)

        agent = await asyncio.to_thread(service.reset_omni, user_id, threads)
        return agent.to_response()

    def activate(request: Request, user_id: str | None, agent: OmniAgent) -> None:
        """Turn the agent's board on before its owner's thread chat is filed into it.

        Opening a thread is what starts an agent working, so the chat launches with
        the agent's guidance, mandate and board tools. Skipped where Factory is off.
        """
        factory = getattr(request.app.state, "factory", None)
        if factory is None or agent.project.user_id != user_id:
            return
        if not factory.enabled_for(user_id):
            return
        ensure_agent_active(
            factory,
            agent.id,
            user_id,
            host_store=getattr(request.app.state, "host_store", None),
        )

    @router.get("/omni-agents/{agent_id}/thread")
    async def get_thread(request: Request, agent_id: str) -> dict[str, Any]:
        """The caller's thread with the agent, or ``null`` when they have none yet."""
        user_id = require_user(request, auth_provider)

        def read() -> dict[str, Any]:
            agent = require_agent(request, user_id, agent_id)
            activate(request, user_id, agent)
            service.mark_opened(user_id, agent)
            return {
                "object": "omni_agent.thread",
                "agent_id": agent.id,
                "conversation_id": threads.current(user_id, agent),
            }

        return await asyncio.to_thread(read)

    @router.put("/omni-agents/{agent_id}/thread")
    async def claim_thread(
        request: Request, agent_id: str, body: ClaimThreadRequest
    ) -> dict[str, Any]:
        """Make a chat the caller's thread, unless they already have a live one.

        ``claimed`` is false when an older chat already is the thread: its id is
        returned and the given chat is archived, so two tabs opening at once end up
        in one thread.
        """
        user_id = require_user(request, auth_provider)

        def claim() -> dict[str, Any]:
            agent = require_agent(request, user_id, agent_id, min_level=LEVEL_EDIT)
            activate(request, user_id, agent)
            winner, claimed = threads.claim(user_id, agent, body.conversation_id)
            return {
                "object": "omni_agent.thread",
                "agent_id": agent.id,
                "conversation_id": winner,
                "claimed": claimed,
            }

        return await asyncio.to_thread(claim)

    return router


__all__ = ["OMNI_BUILTIN", "create_omni_agents_router"]
