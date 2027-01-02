"""People's routes to an Omni Agent's self-edit log, under ``/v1/omni-agents/{agent_id}``.

- ``GET /audit-actions``: anyone with access to the agent sees what the auditor changed,
  each edit's status, and whether they can still undo it. An edit to one person's
  Preferences is shown to that person only.
- ``POST /audit-actions/{action_id}/undo``: in person only, never by the agent itself.
  A shared layer's edit is the agent's Managers' to undo; an edit to someone's
  Preferences is theirs alone. It restores what the edit replaced and keeps the auditor
  from applying it again.

Someone without access gets the same 404 as for a missing agent, and another person's
Preferences edit is a 404 as well.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Query, Request

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.auditor import (
    AuditActionRecord,
    AuditActionStatus,
    AuditActionStore,
    RevertFn,
    TroubleSignal,
)
from omnigent.omni_agents.auditor_passes import record_trouble_signal
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.text_patterns import HEX_ID_PATTERN
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_READ, RESERVED_USER_LOCAL, AuthProvider
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.routes.scheduled_task_permissions import request_from_agent

#: The caller's level on an agent, or ``None`` when the agent doesn't exist for them.
AgentLevelFn = Callable[[Request, str, str | None], int | None]
#: The revert that restores one edit's ``before_snapshot`` in its layer.
RevertResolver = Callable[[Request, str], RevertFn]
#: Refuses, by raising, an Undo whose revert would fail, before anything is written.
RevertCheck = Callable[[Request, AuditActionRecord], None]

_NOT_REVERTED_AGAIN = frozenset({AuditActionStatus.UNDONE, AuditActionStatus.REVERTED})

MANAGERS_ONLY = "Only this agent's Managers can undo its self-edits."


def _not_found() -> OmnigentError:
    return OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)


def _edit_not_found() -> OmnigentError:
    return OmnigentError("Self-edit not found", code=ErrorCode.NOT_FOUND)


def _is_personal(record: AuditActionRecord) -> bool:
    return record.layer is LearningLayer.PERSONAL_PREFERENCES


def visible_to(record: AuditActionRecord, caller: str) -> bool:
    """Whether *caller* may see *record*: a Preferences edit only by its owner."""
    return not _is_personal(record) or record.owner == caller


def may_undo(record: AuditActionRecord, caller: str, level: int) -> bool:
    """Whether *caller*, at *level*, may undo *record* in person."""
    if _is_personal(record):
        return record.owner == caller
    return level >= LEVEL_MANAGE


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
    check_revert: RevertCheck | None = None,
) -> APIRouter:
    """Build the self-edit routes; mount them under ``/v1``.

    :param agent_level: The caller's permission level on the agent.
    :param revert_for: The revert for the agent's layers, given the request and agent id.
    :param check_revert: Runs after the caller may undo and before Undo writes its
        do-not-redo block, so an edit that can't be restored leaves nothing behind.
    """
    router = APIRouter(include_in_schema=False)

    def _caller(request: Request, agent_id: str) -> tuple[str, int]:
        user_id = require_user(request, auth_provider)
        held = agent_level(request, agent_id, user_id)
        if held is None or held < LEVEL_READ:
            raise _not_found()
        return user_id or RESERVED_USER_LOCAL, held

    @router.get("/omni-agents/{agent_id}/audit-actions")
    async def list_audit_actions(
        request: Request, agent_id: str, limit: int = Query(default=50, ge=1, le=200)
    ) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            caller, held = _caller(request, agent_id)
            in_person = not request_from_agent(request)
            records = store.list_actions(agent_id, limit=limit)
            return {
                "actions": [
                    audit_action_view(r, can_undo=in_person and may_undo(r, caller, held))
                    for r in records
                    if visible_to(r, caller)
                ]
            }

        return await asyncio.to_thread(run)

    @router.post("/omni-agents/{agent_id}/audit-actions/{action_id}/undo")
    async def undo_audit_action(request: Request, agent_id: str, action_id: str) -> dict[str, Any]:
        if request_from_agent(request):
            raise OmnigentError(
                "Undo is a person's choice; the agent can't undo its own edits",
                code=ErrorCode.FORBIDDEN,
            )

        def run() -> dict[str, Any]:
            caller, held = _caller(request, agent_id)
            if not HEX_ID_PATTERN.fullmatch(action_id):
                raise _edit_not_found()

            def authorize(record: AuditActionRecord) -> None:
                if not visible_to(record, caller):
                    raise _edit_not_found()
                if not may_undo(record, caller, held):
                    raise OmnigentError(MANAGERS_ONLY, code=ErrorCode.FORBIDDEN)
                # An undone or already reverted edit isn't reverted again.
                if check_revert is not None and record.status not in _NOT_REVERTED_AGAIN:
                    check_revert(request, record)

            updated = store.undo_action(
                agent_id,
                action_id,
                actor_user_id=caller,
                revert_fn=revert_for(request, agent_id),
                authorize=authorize,
            )
            record_trouble_signal(
                agent_id,
                TroubleSignal.STOP_OR_UNDO,
                detail=f"Human undid self-edit {action_id}",
            )
            return audit_action_view(updated, can_undo=True)

        return await asyncio.to_thread(run)

    return router


__all__ = [
    "MANAGERS_ONLY",
    "RevertCheck",
    "audit_action_view",
    "create_omni_auditor_router",
    "may_undo",
    "visible_to",
]
