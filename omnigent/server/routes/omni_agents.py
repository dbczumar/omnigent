"""REST API for Omni Agents (``/v1/omni-agents``).

``/v1/agents`` is the harness-bundle catalog, so agents people chat with live here.
See :mod:`omnigent.server.omni_agents` for how an agent and its threads are stored.
Every handler scopes to the caller: this first version lists only the caller's own
agents, and every agent is private to its owner.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.activation import ensure_agent_active
from omnigent.omni_agents.automations import can_manage_agent
from omnigent.omni_agents.deletion import AgentDeletion
from omnigent.server.auth import AuthProvider
from omnigent.server.omni_agents import (
    OMNI_BUILTIN,
    OmniAgent,
    OmniAgentService,
    OmniAgentThreads,
    creation_announcement,
)
from omnigent.server.routes._auth_helpers import get_session_owner_id, require_user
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

    def require_agent(user_id: str | None, agent_id: str) -> OmniAgent:
        agent = service.get(user_id, agent_id)
        if agent is None:
            raise _not_found()
        return agent

    @router.get("/omni-agents")
    async def list_omni_agents(request: Request) -> dict[str, Any]:
        """The caller's agents, Omni first; creates Omni on first use."""
        user_id = require_user(request, auth_provider)
        agents = await asyncio.to_thread(service.list, user_id)
        return {"object": "list", "data": [agent.to_response() for agent in agents]}

    @router.get("/omni-agents/deleted")
    async def list_deleted_omni_agents(request: Request) -> dict[str, Any]:
        """The caller's deleted agents that can still be restored, newest first."""
        user_id = require_user(request, auth_provider)
        agents = await asyncio.to_thread(service.list_deleted, user_id, now=int(time.time()))
        agents.sort(key=lambda agent: agent.deleted_at or 0, reverse=True)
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
            creator = await asyncio.to_thread(require_agent, user_id, agent.created_by)
            response["announcement"] = creation_announcement(agent, creator)
        return response

    @router.get("/omni-agents/{agent_id}")
    async def get_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(require_agent, user_id, agent_id)
        return agent.to_response()

    @router.patch("/omni-agents/{agent_id}")
    async def update_omni_agent(
        request: Request, agent_id: str, body: UpdateOmniAgentRequest
    ) -> dict[str, Any]:
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(
            lambda: service.update(
                user_id,
                agent_id,
                name=body.name,
                description=body.description,
                instructions=body.instructions,
            )
        )
        if agent is None:
            raise _not_found()
        announce_projects_changed(user_id)
        return agent.to_response()

    @router.post("/omni-agents/{agent_id}/promote")
    async def promote_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """Move an agent another agent made to the top level of the caller's nav."""
        user_id = require_user(request, auth_provider)
        agent = await asyncio.to_thread(service.promote, user_id, agent_id)
        if agent is None:
            raise _not_found()
        return agent.to_response()

    def deletion(request: Request, loop: asyncio.AbstractEventLoop | None = None) -> AgentDeletion:
        """Delete and restore for this request; with *loop*, sessions archive the usual way."""
        handler = getattr(request.app.state, "session_archive", None)
        archive_session = None
        if loop is not None and handler is not None:

            def archive_session(conversation_id: str) -> None:
                owner = (
                    get_session_owner_id(conversation_id, permission_store)
                    if permission_store is not None
                    else None
                )
                if owner is None:
                    raise LookupError(f"Session {conversation_id} has no owner")
                asyncio.run_coroutine_threadsafe(
                    handler(request, owner, conversation_id), loop
                ).result()

        return AgentDeletion(
            service,
            conversation_store,
            getattr(request.app.state, "scheduled_task_store", None),
            getattr(request.app.state, "factory", None),
            archive_session=archive_session,
        )

    def require_manager(request: Request, user_id: str | None, agent: OmniAgent) -> None:
        if not can_manage_agent(
            getattr(request.app.state, "factory", None), agent.project, user_id
        ):
            raise OmnigentError(
                "Only the agent's owner and Managers can delete or restore it",
                code=ErrorCode.FORBIDDEN,
            )

    @router.get("/omni-agents/{agent_id}/deletion")
    async def preview_deletion(request: Request, agent_id: str) -> dict[str, Any]:
        """What deleting the agent would archive, for its confirmation."""
        user_id = require_user(request, auth_provider)

        def read() -> dict[str, Any]:
            agent = require_agent(user_id, agent_id)
            require_manager(request, user_id, agent)
            return deletion(request).preview(agent).to_response()

        return await asyncio.to_thread(read)

    @router.delete("/omni-agents/{agent_id}")
    async def delete_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """Archive the agent and what it owns; it can be restored until ``restore_until``."""
        user_id = require_user(request, auth_provider)

        def delete() -> OmniAgent:
            agent = require_agent(user_id, agent_id)
            require_manager(request, user_id, agent)
            return deletion(request, loop).delete(user_id, agent, now=int(time.time()))

        loop = asyncio.get_running_loop()

        agent = await asyncio.to_thread(delete)
        announce_projects_changed(user_id)
        return agent.to_response()

    @router.post("/omni-agents/{agent_id}/restore")
    async def restore_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        """Bring back a deleted agent with its sessions, automations and board."""
        user_id = require_user(request, auth_provider)

        def restore() -> OmniAgent:
            agent = service.get(user_id, agent_id, include_deleted=True)
            if agent is None:
                raise _not_found()
            require_manager(request, user_id, agent)
            return deletion(request).restore(agent, now=int(time.time()))

        agent = await asyncio.to_thread(restore)
        announce_projects_changed(user_id)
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
            agent = require_agent(user_id, agent_id)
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
            agent = require_agent(user_id, agent_id)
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
