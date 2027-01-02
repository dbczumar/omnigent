"""REST API router for persistent Omni Agents (``/v1/omni-agents``).

Provides owner-scoped agent CRUD, warm-start lifecycle, sidebar ordering,
per-person threads and task chats, task filing, working-state polling, and
settings sub-resources without coupling ``factory/`` back to ``omni_agents/``.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.agent_service import (
    DESCRIPTION_MAX_CHARS,
    INSTRUCTIONS_MAX_CHARS,
    MONTHLY_LIMIT_MAX_MICROS,
    NAME_MAX_CHARS,
    OmniAgentService,
)
from omnigent.omni_agents.agent_threads import OmniAgentThreads
from omnigent.omni_agents.models import (
    ExecutionMode,
    NoticeActionKind,
    SystemNoticeKind,
    TaskFormFactor,
    TaskLifecycleState,
    TaskPriority,
    TaskSourceKind,
)
from omnigent.server.routes._auth_helpers import require_user

if TYPE_CHECKING:
    from omnigent.omni_agents.plain_execution import PlainTaskDispatcher
    from omnigent.omni_agents.state_machine import TaskStateMachine
    from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore
    from omnigent.server.auth import AuthProvider

__all__ = ["create_omni_agent_crud_router"]

_logger = logging.getLogger(__name__)


class OmniAgentOrderRequest(BaseModel):
    """Sidebar order for the caller's custom agents (Omni stays pinned first)."""

    ordered_agent_ids: list[
        Annotated[str, Field(min_length=32, max_length=32, pattern="^[0-9a-f]{32}$")]
    ] = Field(..., max_length=10_000)


class CreateOmniAgentRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=NAME_MAX_CHARS)
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX_CHARS)
    instructions: str | None = Field(default=None, max_length=INSTRUCTIONS_MAX_CHARS)
    created_by: str | None = Field(default=None, min_length=1, max_length=64)
    chosen_name: str | None = Field(default=None, min_length=1, max_length=NAME_MAX_CHARS)
    icon: str | None = Field(default=None, min_length=1, max_length=32)
    warm: bool = False
    worker_harness: str | None = Field(default=None, min_length=1, max_length=64)
    chat_agent_id: str | None = Field(default=None, min_length=1, max_length=64)
    model: str | None = Field(default=None, min_length=1, max_length=256)
    effort: str | None = Field(default=None, min_length=1, max_length=32)

    @model_validator(mode="after")
    def _validate_combinations(self) -> CreateOmniAgentRequest:
        if self.created_by is not None and self.name is None:
            raise ValueError("An agent creating another agent must name it")
        if self.warm and self.name is not None:
            raise ValueError("Only an unnamed new agent starts warm")
        if self.name is not None and self.chosen_name is not None:
            raise ValueError("Give a name or a chosen_name, not both")
        if self.chat_agent_id is not None and self.worker_harness is None:
            raise ValueError("chat_agent_id requires worker_harness")
        return self


class UpdateOmniAgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=NAME_MAX_CHARS)
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX_CHARS)
    instructions: str | None = Field(default=None, max_length=INSTRUCTIONS_MAX_CHARS)
    icon: str | None = Field(default=None, min_length=1, max_length=32)
    monthly_limit_micros: int | None = Field(default=None, gt=0, le=MONTHLY_LIMIT_MAX_MICROS)
    model: str | None = Field(default=None, min_length=1, max_length=256)
    effort: str | None = Field(default=None, min_length=1, max_length=32)


class TransferOmniAgentRequest(BaseModel):
    to: str = Field(min_length=1, max_length=128)
    kind: Literal["person", "service_principal"] = "person"


class ClaimThreadRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=64)


class NewOmniAgentTaskRequest(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    description: str = Field(default="", max_length=16_000)
    target_date: str | None = Field(default=None, max_length=32)
    priority: Literal["none", "low", "normal", "medium", "high", "urgent"] | None = None

    @field_validator("title")
    @classmethod
    def _non_empty_title(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A task needs a title")
        return value.strip()

    @field_validator("target_date")
    @classmethod
    def _valid_iso_day(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        datetime.date.fromisoformat(value.strip())
        return value.strip()


_TASK_PRIORITY_MAP: dict[str, TaskPriority] = {
    "none": TaskPriority.NORMAL,
    "low": TaskPriority.LOW,
    "normal": TaskPriority.NORMAL,
    "medium": TaskPriority.NORMAL,
    "high": TaskPriority.HIGH,
    "urgent": TaskPriority.URGENT,
}

_TASK_PRIORITY_NUMBER: dict[TaskPriority, int] = {
    TaskPriority.LOW: 1,
    TaskPriority.NORMAL: 2,
    TaskPriority.HIGH: 3,
    TaskPriority.URGENT: 4,
}


def _not_found() -> OmnigentError:
    return OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)


def create_omni_agent_crud_router(
    *,
    service: OmniAgentService,
    threads: OmniAgentThreads | None,
    auth_provider: AuthProvider | None,
    orchestration_store: SqlAlchemyOmniOrchestrationStore | None = None,
    state_machine: TaskStateMachine | None = None,
    dispatcher: PlainTaskDispatcher | None = None,
) -> APIRouter:
    """Build the ``/v1/omni-agents`` CRUD and thread router."""
    router = APIRouter(include_in_schema=False)

    def _caller(request: Request) -> str | None:
        return require_user(request, auth_provider)

    def _require_agent(agent_id: str, user_id: str | None, *, include_deleted: bool = False):
        record = service.get_agent(agent_id, user_id, include_deleted=include_deleted)
        if record is None:
            raise _not_found()
        return record

    @router.get("/omni-agents")
    async def list_omni_agents(request: Request) -> dict[str, Any]:
        user_id = _caller(request)
        agents = await asyncio.to_thread(service.list_agents, user_id)
        return {"object": "list", "data": [agent.to_dict() for agent in agents]}

    @router.put("/omni-agents/order", status_code=204)
    async def save_omni_agent_order(request: Request, body: OmniAgentOrderRequest) -> Response:
        user_id = _caller(request)
        await asyncio.to_thread(service.save_order, user_id, list(body.ordered_agent_ids))
        return Response(status_code=204)

    @router.get("/omni-agents/working")
    async def get_omni_agents_working(request: Request) -> dict[str, Any]:
        user_id = _caller(request)

        def _compute() -> dict[str, Any]:
            if orchestration_store is None:
                return {"agents": [], "tasks": [], "needs_you": {}, "needs_you_asks": {}}
            owner_key = user_id or ""
            page = orchestration_store.list_tasks(
                owner_user_id=owner_key,
                states=(TaskLifecycleState.RUNNING,),
                limit=200,
            )
            agent_ids = sorted({task.agent_id for task in page.tasks})
            task_refs = [
                {"project_id": task.agent_id, "ticket_id": task.id} for task in page.tasks
            ]
            return {
                "agents": agent_ids,
                "tasks": task_refs,
                "needs_you": {},
                "needs_you_asks": {},
            }

        return await asyncio.to_thread(_compute)

    @router.get("/omni-agents/deleted")
    async def list_deleted_omni_agents(request: Request) -> dict[str, Any]:
        user_id = _caller(request)
        deleted = await asyncio.to_thread(service.list_deleted, user_id)
        return {"object": "list", "data": [agent.to_dict() for agent in deleted]}

    @router.post("/omni-agents")
    async def create_omni_agent(request: Request, body: CreateOmniAgentRequest) -> dict[str, Any]:
        user_id = _caller(request)

        def _create() -> dict[str, Any]:
            created = service.create_agent(
                user_id,
                name=body.name,
                chosen_name=body.chosen_name,
                description=body.description,
                instructions=body.instructions,
                icon=body.icon,
                warm=body.warm,
                worker_harness=body.worker_harness,
                chat_agent_id=body.chat_agent_id,
                model=body.model,
                effort=body.effort,
                created_by=body.created_by,
            )
            return created.to_dict()

        return await asyncio.to_thread(_create)

    @router.post("/omni-agents/omni/reset")
    async def reset_omni(request: Request) -> dict[str, Any]:
        user_id = _caller(request)

        def _run() -> dict[str, Any]:
            omni = service.reset_omni(user_id)
            if threads is not None:
                threads.archive_thread(omni.id, user_id)
            return omni.to_dict()

        return await asyncio.to_thread(_run)

    @router.get("/omni-agents/{agent_id}")
    async def get_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        record = await asyncio.to_thread(_require_agent, agent_id, user_id)
        return record.to_dict()

    @router.patch("/omni-agents/{agent_id}")
    async def update_omni_agent(
        request: Request, agent_id: str, body: UpdateOmniAgentRequest
    ) -> dict[str, Any]:
        user_id = _caller(request)
        fields = body.model_dump(exclude_unset=True)
        request.app.state.omni_agents_loop = asyncio.get_running_loop()

        def _update() -> dict[str, Any]:
            updated = service.update_agent(agent_id, user_id, fields=fields)
            payload = updated.to_dict()
            if (
                "monthly_limit_micros" in fields
                and state_machine is not None
                and threads is not None
            ):
                new_limit = payload.get("monthly_limit_micros")
                still_over = (
                    isinstance(new_limit, int)
                    and new_limit > 0
                    and bool(
                        threads.monthly_spend(agent_id, limit_micros=new_limit).get("over_limit")
                    )
                )
                if not still_over:
                    owner_id = user_id or updated.project.user_id or ""
                    result = state_machine.bulk_unblock(
                        owner_id,
                        f"budget:agent:{agent_id}",
                        change_summary="Spend limit updated — re-queued for execution",
                    )
                    if dispatcher is not None and dispatcher.can_launch:
                        failed_task_ids: list[str] = []
                        last_error: str | None = None
                        for task_id in result.resumed_task_ids:
                            try:
                                dispatcher.dispatch(
                                    task_id,
                                    owner_user_id=owner_id,
                                    require_turn_delivery=True,
                                )
                            except Exception as exc:
                                _logger.exception(
                                    "Could not resume task %s after updating monthly spend limit",
                                    task_id,
                                )
                                failed_task_ids.append(task_id)
                                last_error = str(exc) or type(exc).__name__
                        if failed_task_ids:
                            detail = (
                                "The spend limit was updated, but execution could not be started"
                                f" ({last_error}). Bind a live host for this agent or retry."
                                if last_error
                                else "The spend limit was updated, but execution could not be "
                                "started. Bind a live host for this agent or retry."
                            )
                            state_machine.record_systemic_blocker(
                                owner_id,
                                SystemNoticeKind.HARNESS_UNAVAILABLE,
                                f"dispatch:agent:{agent_id}",
                                "Could not start resumed task",
                                detail,
                                failed_task_ids,
                                agent_id=agent_id,
                                action_kind=NoticeActionKind.BULK_UNBLOCK,
                                target_state=TaskLifecycleState.STUCK,
                            )
            return payload

        return await asyncio.to_thread(_update)

    @router.delete("/omni-agents/{agent_id}")
    async def delete_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        deleted = await asyncio.to_thread(service.delete_agent, agent_id, user_id)
        return deleted.to_dict()

    @router.post("/omni-agents/{agent_id}/restore")
    async def restore_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        restored = await asyncio.to_thread(service.restore_agent, agent_id, user_id)
        return restored.to_dict()

    @router.post("/omni-agents/{agent_id}/purge", status_code=204)
    async def purge_omni_agent(request: Request, agent_id: str) -> Response:
        user_id = _caller(request)
        await asyncio.to_thread(service.purge_agent, agent_id, user_id)
        return Response(status_code=204)

    @router.get("/omni-agents/{agent_id}/deletion")
    async def get_omni_agent_deletion(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)

        def _preview() -> dict[str, Any]:
            _require_agent(agent_id, user_id)
            sessions = (
                threads.count_agent_sessions(agent_id, user_id) if threads is not None else 0
            )
            return {
                "object": "omni_agent.deletion",
                "sessions": sessions,
                "automations": 0,
                "agents": [],
            }

        return await asyncio.to_thread(_preview)

    @router.post("/omni-agents/{agent_id}/claim-warm")
    async def claim_warm_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        claimed = await asyncio.to_thread(service.claim_warm, agent_id, user_id)
        return claimed.to_dict()

    @router.post("/omni-agents/{agent_id}/discard-warm", status_code=204)
    async def discard_warm_omni_agent(request: Request, agent_id: str) -> Response:
        user_id = _caller(request)

        def _discard() -> None:
            if threads is not None and threads.count_agent_sessions(agent_id, user_id) > 0:
                return
            service.discard_warm(agent_id, user_id)

        await asyncio.to_thread(_discard)
        return Response(status_code=204)

    @router.post("/omni-agents/{agent_id}/activate")
    async def activate_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        record = await asyncio.to_thread(_require_agent, agent_id, user_id)
        return {"id": record.id}

    @router.post("/omni-agents/{agent_id}/promote")
    async def promote_omni_agent(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        promoted = await asyncio.to_thread(service.promote_agent, agent_id, user_id)
        return promoted.to_dict()

    @router.post("/omni-agents/{agent_id}/transfer")
    async def transfer_omni_agent(
        request: Request, agent_id: str, body: TransferOmniAgentRequest
    ) -> dict[str, Any]:
        user_id = _caller(request)
        updated = await asyncio.to_thread(service.transfer_agent, agent_id, user_id, to=body.to)
        return updated.to_dict()

    @router.delete("/omni-agents/{agent_id}/transfer")
    async def cancel_omni_agent_transfer(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        updated = await asyncio.to_thread(service.cancel_transfer, agent_id, user_id)
        return updated.to_dict()

    @router.post("/omni-agents/{agent_id}/identity")
    async def set_omni_agent_identity(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        updated = await asyncio.to_thread(service.accept_identity, agent_id, user_id)
        return updated.to_dict()

    @router.get("/omni-agents/{agent_id}/thread")
    async def get_omni_agent_thread(
        request: Request, agent_id: str, peek: bool = False
    ) -> dict[str, Any]:
        user_id = _caller(request)

        def _run() -> dict[str, Any]:
            _require_agent(agent_id, user_id)
            conversation_id = (
                threads.get_thread(agent_id, user_id, peek=peek) if threads is not None else None
            )
            return {"agent_id": agent_id, "conversation_id": conversation_id}

        return await asyncio.to_thread(_run)

    @router.put("/omni-agents/{agent_id}/thread")
    async def claim_omni_agent_thread(
        request: Request, agent_id: str, body: ClaimThreadRequest
    ) -> dict[str, Any]:
        user_id = _caller(request)

        def _run() -> dict[str, Any]:
            _require_agent(agent_id, user_id)
            if threads is None:
                raise OmnigentError("Threads are unavailable", code=ErrorCode.INTERNAL_ERROR)
            conversation_id, claimed = threads.claim_thread(
                agent_id, user_id, body.conversation_id
            )
            return {
                "agent_id": agent_id,
                "conversation_id": conversation_id,
                "claimed": claimed,
            }

        return await asyncio.to_thread(_run)

    @router.get("/omni-agents/{agent_id}/tasks/{ticket_id}/chat")
    async def get_omni_agent_task_chat(
        request: Request, agent_id: str, ticket_id: str
    ) -> dict[str, Any]:
        user_id = _caller(request)

        def _run() -> dict[str, Any]:
            _require_agent(agent_id, user_id)
            conversation_id = (
                threads.get_task_chat(agent_id, ticket_id, user_id)
                if threads is not None
                else None
            )
            return {
                "agent_id": agent_id,
                "ticket_id": ticket_id,
                "conversation_id": conversation_id,
            }

        return await asyncio.to_thread(_run)

    @router.put("/omni-agents/{agent_id}/tasks/{ticket_id}/chat")
    async def claim_omni_agent_task_chat(
        request: Request, agent_id: str, ticket_id: str, body: ClaimThreadRequest
    ) -> dict[str, Any]:
        user_id = _caller(request)

        def _run() -> dict[str, Any]:
            _require_agent(agent_id, user_id)
            if threads is None:
                raise OmnigentError("Threads are unavailable", code=ErrorCode.INTERNAL_ERROR)
            conversation_id, claimed = threads.claim_task_chat(
                agent_id, ticket_id, user_id, body.conversation_id
            )
            return {
                "agent_id": agent_id,
                "ticket_id": ticket_id,
                "conversation_id": conversation_id,
                "claimed": claimed,
            }

        return await asyncio.to_thread(_run)

    @router.post("/omni-agents/{agent_id}/tasks/{ticket_id}/chat")
    async def open_omni_agent_task_chat(
        request: Request, agent_id: str, ticket_id: str
    ) -> dict[str, Any]:
        user_id = _caller(request)

        def _run() -> dict[str, Any]:
            record = _require_agent(agent_id, user_id)
            if orchestration_store is not None and state_machine is not None:
                task = orchestration_store.get_task(ticket_id)
                if (
                    task is not None
                    and task.agent_id == agent_id
                    and task.state == TaskLifecycleState.QUEUED
                ):
                    limit_micros = record.to_dict().get("monthly_limit_micros")
                    over_limit = (
                        threads is not None
                        and isinstance(limit_micros, int)
                        and limit_micros > 0
                        and bool(
                            threads.monthly_spend(agent_id, limit_micros=limit_micros).get(
                                "over_limit"
                            )
                        )
                    )
                    if not over_limit:
                        state_machine.transition_task(
                            task.id,
                            TaskLifecycleState.RUNNING,
                            change_summary="Opened task chat",
                        )
            if threads is None:
                return {
                    "agent_id": agent_id,
                    "ticket_id": ticket_id,
                    "conversation_id": None,
                    "created": False,
                    "launch": None,
                }
            return threads.open_task_chat(agent_id, ticket_id, user_id)

        return await asyncio.to_thread(_run)

    @router.post("/omni-agents/{agent_id}/tasks")
    async def file_omni_agent_task(
        request: Request, agent_id: str, body: NewOmniAgentTaskRequest
    ) -> dict[str, Any]:
        user_id = _caller(request)

        def _run() -> dict[str, Any]:
            _require_agent(agent_id, user_id)
            if state_machine is None:
                raise OmnigentError(
                    "Task orchestration store is unavailable", code=ErrorCode.INTERNAL_ERROR
                )
            priority = _TASK_PRIORITY_MAP.get(body.priority or "normal", TaskPriority.NORMAL)
            requester_session_id = (
                threads.get_thread(agent_id, user_id, peek=True) if threads is not None else None
            )
            description = body.description.strip() or None
            record = state_machine.create_task(
                owner_user_id=user_id or "",
                agent_id=agent_id,
                project_id=agent_id,
                title=body.title,
                description=description,
                change_summary=body.description[:500] if body.description else "",
                priority=priority,
                form_factor=TaskFormFactor.TASK,
                execution_mode=ExecutionMode.DIRECT_WORKER,
                source_kind=TaskSourceKind.USER,
                requester_session_id=requester_session_id,
            )
            return {
                "id": record.id,
                "project_id": agent_id,
                "title": record.title,
                "description": body.description,
                "stage_id": record.state.value,
                "priority": _TASK_PRIORITY_NUMBER.get(record.priority, 2),
                "labels": [],
                "target_date": body.target_date,
                "created_at": record.created_at,
                "updated_at": record.updated_at,
            }

        return await asyncio.to_thread(_run)

    @router.get("/omni-agents/{agent_id}/spend")
    async def get_omni_agent_spend(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)

        def _run() -> dict[str, Any]:
            record = _require_agent(agent_id, user_id)
            limit_micros = record.to_dict()["monthly_limit_micros"]
            if threads is not None:
                return threads.monthly_spend(agent_id, limit_micros=limit_micros)
            month = datetime.datetime.now(datetime.UTC).strftime("%Y-%m")
            return {
                "object": "omni_agent.spend",
                "agent_id": agent_id,
                "unit": "micro_usd",
                "month": month,
                "tracked": False,
                "spent_micros": 0,
                "approximation_reasons": [],
                "limit_micros": limit_micros,
                "remaining_micros": limit_micros,
                "over_limit": False,
                "tasks": {"status": "untracked", "days": 0, "by_task": {}},
            }

        return await asyncio.to_thread(_run)

    @router.get("/omni-agents/{agent_id}/sources")
    async def get_omni_agent_sources(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        await asyncio.to_thread(_require_agent, agent_id, user_id)
        return {"object": "list", "data": []}

    @router.get("/omni-agents/{agent_id}/standing-approvals")
    async def list_omni_agent_standing_approvals(
        request: Request, agent_id: str, owner: str = "me"
    ) -> dict[str, Any]:
        del owner
        user_id = _caller(request)
        await asyncio.to_thread(_require_agent, agent_id, user_id)
        return {"object": "list", "data": []}

    @router.delete("/omni-agents/{agent_id}/standing-approvals/{approval_id}", status_code=204)
    async def revoke_omni_agent_standing_approval(
        request: Request, agent_id: str, approval_id: str
    ) -> Response:
        del approval_id
        user_id = _caller(request)
        await asyncio.to_thread(_require_agent, agent_id, user_id)
        return Response(status_code=204)

    @router.get("/omni-agents/{agent_id}/slack/app")
    async def get_omni_agent_slack_app(request: Request, agent_id: str) -> dict[str, Any]:
        user_id = _caller(request)
        await asyncio.to_thread(_require_agent, agent_id, user_id)
        return {
            "object": "omni_agent.slack_app",
            "state": "none",
            "available": False,
            "unavailable_reason": "Slack app integration is not enabled on this server.",
            "can_add": False,
        }

    return router
