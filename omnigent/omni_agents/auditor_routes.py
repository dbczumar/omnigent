"""People's routes to an Omni Agent's self-edit log, under ``/v1/omni-agents/{agent_id}``.

- ``GET /audit-actions``: anyone with access to the agent sees what the auditor changed,
  each edit's status, and whether it can still be undone.
- ``POST /audit-actions/{action_id}/undo``: the agent's Managers only, in person. It
  restores what the edit replaced and keeps the auditor from applying it again. The agent
  itself can't call it.

Someone without access gets the same 404 as for a missing agent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Query, Request

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.auditor import AuditActionRecord, AuditActionStore, RevertFn
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_READ, RESERVED_USER_LOCAL, AuthProvider
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.routes.scheduled_task_permissions import request_from_agent

#: The caller's level on an agent, or ``None`` when the agent doesn't exist for them.
AgentLevelFn = Callable[[Request, str, str | None], int | None]
#: The revert that restores one edit's ``before_snapshot`` in its layer.
RevertResolver = Callable[[Request, str], RevertFn]

MANAGERS_ONLY = "Only this agent's Managers can undo its self-edits."


def _not_found() -> OmnigentError:
    return OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)


def audit_action_view(record: AuditActionRecord, *, can_undo: bool) -> dict[str, Any]:
    """How the API shows one self-edit."""
    view = record.model_dump(mode="json")
    view["undo_available"] = can_undo and record.undo_available
    return view


def create_omni_auditor_router(
    store: AuditActionStore,
    *,
    auth_provider: AuthProvider | None,
    agent_level: AgentLevelFn,
    revert_for: RevertResolver,
) -> APIRouter:
    """Build the self-edit routes; mount them under ``/v1``.

    :param agent_level: The caller's permission level on the agent.
    :param revert_for: The revert for the agent's layers, given the request and agent id.
    """
    router = APIRouter(include_in_schema=False)

    def _level(request: Request, agent_id: str, needed: int) -> tuple[str | None, int]:
        user_id = require_user(request, auth_provider)
        held = agent_level(request, agent_id, user_id)
        if held is None or held < LEVEL_READ:
            raise _not_found()
        if held < needed:
            raise OmnigentError(MANAGERS_ONLY, code=ErrorCode.FORBIDDEN)
        return user_id, held

    @router.get("/omni-agents/{agent_id}/audit-actions")
    async def list_audit_actions(
        request: Request, agent_id: str, limit: int = Query(default=50, ge=1, le=200)
    ) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            _user, held = _level(request, agent_id, LEVEL_READ)
            can_undo = held >= LEVEL_MANAGE and not request_from_agent(request)
            records = store.list_actions(agent_id, limit=limit)
            return {"actions": [audit_action_view(r, can_undo=can_undo) for r in records]}

        return await asyncio.to_thread(run)

    @router.post("/omni-agents/{agent_id}/audit-actions/{action_id}/undo")
    async def undo_audit_action(request: Request, agent_id: str, action_id: str) -> dict[str, Any]:
        if request_from_agent(request):
            raise OmnigentError(
                "Undo is a Manager's choice; the agent can't undo its own edits",
                code=ErrorCode.FORBIDDEN,
            )

        def run() -> dict[str, Any]:
            user_id, _held = _level(request, agent_id, LEVEL_MANAGE)
            record = store.get_action(agent_id, action_id)
            if record is None:
                raise OmnigentError("Self-edit not found", code=ErrorCode.NOT_FOUND)
            updated = store.undo_action(
                agent_id,
                action_id,
                actor_user_id=user_id or RESERVED_USER_LOCAL,
                revert_fn=revert_for(request, agent_id),
            )
            return audit_action_view(updated, can_undo=True)

        return await asyncio.to_thread(run)

    return router


__all__ = ["MANAGERS_ONLY", "audit_action_view", "create_omni_auditor_router"]
