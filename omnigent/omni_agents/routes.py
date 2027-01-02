"""HTTP routes for task lifecycles, hand-offs, the "Needs you" feed and system notices.

Every route resolves the caller through the server's auth provider and reads or
writes only the caller's own records; another owner's record (or session) answers
404, as a missing one does, and so does every route while the feature is off for
the caller. Store and state machine calls are synchronous, so each runs
on a worker thread to keep the event loop free.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, Annotated, Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from omnigent.omni_agents.goals import GoalStore

from omnigent.db.db_models import current_workspace_id
from omnigent.db.omni_agents_models import SqlOmniSystemNotice
from omnigent.omni_agents.models import (
    HandoffRecord,
    NeedsYouItemKind,
    NeedsYouStatus,
    ProgressCardPayload,
    SystemNotice,
    SystemNoticeStatus,
    TaskLifecycle,
    TaskLifecycleState,
    TaskPriority,
    TaskSourceKind,
)
from omnigent.omni_agents.records import (
    MAX_PAGE_SIZE,
    NOTICE_CODECS,
    NOTICE_STATUS,
    CapacityExceededError,
    to_record,
)
from omnigent.omni_agents.schemas import (
    AnswerNeedsYouRequest,
    BulkUnblockRequest,
    CreateHandoffRequest,
    CreateTaskRequest,
    DispatchPlainRequest,
    Id,
    TransitionHandoffRequest,
    TransitionTaskRequest,
)
from omnigent.omni_agents.state_machine import InvalidTransitionError, TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore
from omnigent.server.auth import RESERVED_USER_LOCAL, AuthProvider
from omnigent.server.routes._auth_helpers import require_user
from omnigent.util.uuid import parse_uuid

__all__ = ["create_omni_agents_router"]

_T = TypeVar("_T")
_NOT_FOUND = "not found"
_MAX_QUERY_CHARS = 200
_MAX_STATE_FILTERS = len(TaskLifecycleState)
_MAX_CURSOR_CHARS = 128

PromptAnswerSink = Callable[[str, str | None, dict[str, Any]], None]
"""``(session_id, prompt_ref, answer)``: delivers a Needs-you answer to the waiting prompt."""


def _path_id(value: str) -> str:
    """A path id that is not a uuid names no record, so it answers 404."""
    parsed = parse_uuid(value)
    if parsed is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return parsed


def _dump(record: Any) -> dict[str, Any] | None:
    return None if record is None else dataclasses.asdict(record)


def _task_source(task: TaskLifecycle) -> dict[str, Any] | None:
    """Build the structured ``GlobalTaskSource`` payload for *task*, or ``None``."""
    kind_enum = task.source_kind
    chat_url = f"/c/{task.requester_session_id}" if task.requester_session_id else None
    url = task.source_url or chat_url
    if kind_enum is None and not url:
        return None
    if kind_enum is TaskSourceKind.SCHEDULE:
        kind, name = "schedule", "Schedule"
    elif kind_enum in (TaskSourceKind.AGENT, TaskSourceKind.HANDOFF):
        kind, name = "agent", "Another agent"
    elif kind_enum is TaskSourceKind.EXTERNAL:
        kind, name = "chat", "External"
        if url:
            lower = url.lower()
            if "slack.com" in lower:
                kind, name = "slack", "Slack"
            elif "github.com" in lower:
                kind, name = "github", "GitHub"
            elif "pagerduty.com" in lower:
                kind, name = "pagerduty", "PagerDuty"
            elif "atlassian.net" in lower or "jira" in lower:
                kind, name = "jira", "Jira"
            elif "linear.app" in lower:
                kind, name = "linear", "Linear"
    else:
        kind, name = "chat", "Chat"
    return {
        "kind": kind,
        "name": name,
        "where": None,
        "who": task.owner_user_id,
        "when": task.created_at,
        "url": url,
        "quote": None,
        "automation": None,
    }


_STAGE_NAMES: dict[TaskLifecycleState, str] = {
    TaskLifecycleState.QUEUED: "Queued",
    TaskLifecycleState.RUNNING: "In progress",
    TaskLifecycleState.WAITING_ON_USER: "Needs you",
    TaskLifecycleState.WAITING_ON_DEPENDENCY: "Waiting",
    TaskLifecycleState.PAUSED_BUDGET: "Paused",
    TaskLifecycleState.STUCK: "Stuck",
    TaskLifecycleState.DONE: "Done",
    TaskLifecycleState.CANCELED: "Canceled",
}


def _task_stage(state: TaskLifecycleState) -> dict[str, Any]:
    """Build the ``GlobalTask.stage`` shape expected by the Tasks/Inbox UI."""
    is_done = state == TaskLifecycleState.DONE
    is_canceled = state == TaskLifecycleState.CANCELED
    return {
        "id": state.value,
        "name": _STAGE_NAMES.get(state, state.value.replace("_", " ").capitalize()),
        "is_complete": is_done or is_canceled,
        "outcome": "done" if is_done else ("cancelled" if is_canceled else None),
    }


def _dump_task(task: TaskLifecycle, goals_by_id: dict[str, Any] | None = None) -> dict[str, Any]:
    """Serialize a task with frontend-facing lifecycle, goal summary, and source metadata."""
    data = dataclasses.asdict(task)
    data["lifecycle_state"] = task.state.value
    data["stage"] = _task_stage(task.state)
    data["started"] = task.state != TaskLifecycleState.QUEUED
    data["paused"] = "budget" if task.state == TaskLifecycleState.PAUSED_BUDGET else None
    data["canceled"] = task.state == TaskLifecycleState.CANCELED
    data["needs_you"] = task.state in (
        TaskLifecycleState.WAITING_ON_USER,
        TaskLifecycleState.STUCK,
    )
    data["latest_update"] = task.change_summary
    goal_obj = (goals_by_id or {}).get(task.goal_id) if task.goal_id else None
    if goal_obj is not None:
        status_val = getattr(goal_obj.status, "value", str(goal_obj.status))
        data["goal"] = {"id": goal_obj.id, "title": goal_obj.title, "status": status_val}
    else:
        data["goal"] = None
    data["source"] = _task_source(task)
    return data


def _task_and_card(
    result: tuple[TaskLifecycle, ProgressCardPayload | None],
) -> dict[str, Any]:
    task, card = result
    return {"task": _dump(task), "progress_card": _dump(card)}


def _parse_states(raw: list[str] | None) -> list[TaskLifecycleState] | None:
    """Accept repeated ``state=`` params, comma-separated values, or both."""
    if not raw:
        return None
    names = {part.strip() for value in raw for part in value.split(",") if part.strip()}
    if not names:
        return None
    if len(names) > _MAX_STATE_FILTERS:
        raise HTTPException(status_code=422, detail="too many state filters")
    try:
        return sorted(TaskLifecycleState(name) for name in names)
    except ValueError as exc:
        allowed = ", ".join(state.value for state in TaskLifecycleState)
        raise HTTPException(status_code=422, detail=f"state must be one of: {allowed}") from exc


async def _call(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Run a synchronous store or state machine call and map its errors to HTTP."""
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=_NOT_FOUND) from exc
    except InvalidTransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CapacityExceededError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def create_omni_agents_router(
    *,
    store: SqlAlchemyOmniOrchestrationStore,
    state_machine: TaskStateMachine,
    auth_provider: AuthProvider | None,
    plain_dispatcher: Any | None = None,
    enabled_for: Callable[[str], bool] | None = None,
    session_owner: Callable[[str], str | None] | None = None,
    prompt_answer_sink: PromptAnswerSink | None = None,
    active_agent_ids: Callable[[str], Collection[str]] | None = None,
) -> APIRouter:
    """Build the orchestration router; the caller mounts it under ``/v1``.

    :param store: Store for the orchestration records.
    :param state_machine: The single writer of task and hand-off state.
    :param auth_provider: Resolves the caller from each request.
    :param plain_dispatcher: Optional object whose ``dispatch(task_id, *,
        owner_user_id, worker_session_id, host_id)`` starts a plain task and
        returns ``(task, progress_card)``. Without one, dispatch only moves the
        task to ``running``.
    :param enabled_for: Optional per-caller feature gate; while it answers
        ``False`` every route answers 404.
    :param session_owner: Optional resolver from a session id to its owner. When
        set, a session id a caller names must be one the caller owns.
    :param prompt_answer_sink: Optional ``(session_id, prompt_ref, answer)``
        callback that delivers a Needs-you answer to the session waiting on it.
    :returns: The configured router.
    """

    def _owner(request: Request) -> str:
        user_id = require_user(request, auth_provider)
        return user_id if user_id is not None else RESERVED_USER_LOCAL

    async def _feature_gate(request: Request) -> None:
        if enabled_for is not None and not await asyncio.to_thread(enabled_for, _owner(request)):
            raise HTTPException(status_code=404, detail=_NOT_FOUND)

    router = APIRouter(dependencies=[Depends(_feature_gate)])

    async def _require_owned_session(session_id: str | None, owner: str) -> None:
        """Another owner's session answers 404, so its existence is not disclosed."""
        if session_id is None or session_owner is None:
            return
        if await asyncio.to_thread(session_owner, session_id) != owner:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)

    async def _owned_task(task_id: str, owner: str) -> TaskLifecycle:
        task = await _call(store.get_task, _path_id(task_id))
        if task is None or task.owner_user_id != owner:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        return task

    async def _owned_handoff(handoff_id: str, owner: str) -> HandoffRecord:
        handoff = await _call(store.get_handoff, _path_id(handoff_id))
        if handoff is None:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        await _owned_task(handoff.source_task_id, owner)
        return handoff

    # ── Tasks ──────────────────────────────────────────

    def _readable_goals_by_id(request: Request, owner: str, goal_ids: list[str]) -> dict[str, Any]:
        goal_store: GoalStore | None = getattr(request.app.state, "goal_store", None)
        if goal_store is None or not goal_ids or not hasattr(goal_store, "get_goals_by_ids"):
            return {}
        raw: dict[str, Any] = goal_store.get_goals_by_ids(goal_ids)
        resolver = getattr(request.app.state, "goal_access_resolver", None)
        if resolver is None:
            # Without a resolver (e.g. minimal unit tests), still block other users'
            # personal goals.
            return {
                gid: g
                for gid, g in raw.items()
                if getattr(g, "agent_id", None) is not None
                or getattr(g, "owner_user_id", None) in (None, owner)
            }
        from omnigent.omni_agents.goal_tools import can_read_agent_goals

        allowed: dict[str, Any] = {}
        agent_ok: dict[str, bool] = {}
        for gid, goal in raw.items():
            agent_id = getattr(goal, "agent_id", None)
            if agent_id is None:
                if getattr(goal, "owner_user_id", None) == owner:
                    allowed[gid] = goal
            else:
                if agent_id not in agent_ok:
                    access = resolver.resolve_agent(owner, agent_id)
                    agent_ok[agent_id] = access is not None and can_read_agent_goals(access)
                if agent_ok[agent_id]:
                    allowed[gid] = goal
        return allowed

    @router.get("/factory/tasks")
    async def list_tasks(
        request: Request,
        agent_id: Annotated[Id | None, Query()] = None,
        goal_id: Annotated[Id | None, Query()] = None,
        state: Annotated[list[str] | None, Query()] = None,
        priority: TaskPriority | None = None,
        q: Annotated[str | None, Query(max_length=_MAX_QUERY_CHARS)] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        owner = _owner(request)
        states = _parse_states(state)
        active_agents = (
            await asyncio.to_thread(active_agent_ids, owner)
            if active_agent_ids is not None
            else None
        )
        try:
            page = await asyncio.to_thread(
                store.list_tasks,
                owner_user_id=owner,
                agent_id=agent_id,
                goal_id=goal_id,
                states=states,
                priority=priority,
                query=q,
                limit=limit,
                cursor=cursor,
                active_agent_ids=active_agents,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        goal_ids = [task.goal_id for task in page.tasks if task.goal_id]
        goals_by_id = await asyncio.to_thread(_readable_goals_by_id, request, owner, goal_ids)
        return {
            "tasks": [_dump_task(task, goals_by_id) for task in page.tasks],
            "next_cursor": page.next_cursor,
            # The count on this page; a full count would need an unbounded scan.
            "total_count": len(page.tasks),
        }

    @router.post("/factory/tasks", status_code=201)
    async def create_task(request: Request, body: CreateTaskRequest) -> dict[str, Any]:
        owner = _owner(request)
        if body.parent_task_id is not None:
            await _owned_task(body.parent_task_id, owner)
        await _require_owned_session(body.requester_session_id, owner)
        task = await _call(
            state_machine.create_task,
            owner_user_id=owner,
            agent_id=body.agent_id,
            project_id=body.project_id,
            title=body.title,
            description=body.description,
            change_summary=body.change_summary,
            parent_task_id=body.parent_task_id,
            step=body.step.to_step() if body.step is not None else None,
            goal_id=body.goal_id,
            ticket_id=body.ticket_id,
            priority=body.priority,
            form_factor=body.form_factor,
            execution_mode=body.execution_mode,
            source_kind=body.source_kind,
            source_url=body.source_url,
            requester_session_id=body.requester_session_id,
        )
        return dataclasses.asdict(task)

    @router.get("/factory/tasks/{task_id}")
    async def get_task(request: Request, task_id: str) -> dict[str, Any]:
        owner = _owner(request)
        task = await _owned_task(task_id, owner)
        handoffs = await _call(store.list_handoffs_for_task, task.id)
        feed = await _call(store.list_needs_you_feed, owner, task_id=task.id)
        goals_by_id = await asyncio.to_thread(
            _readable_goals_by_id,
            request,
            owner,
            [task.goal_id] if task.goal_id else [],
        )
        return {
            "task": _dump_task(task, goals_by_id),
            "handoffs": [_dump(handoff) for handoff in handoffs],
            "needs_you": [_dump(item) for item in feed.items],
        }

    @router.patch("/factory/tasks/{task_id}")
    async def transition_task(
        request: Request, task_id: str, body: TransitionTaskRequest
    ) -> dict[str, Any]:
        task = await _owned_task(task_id, _owner(request))
        if body.state == TaskLifecycleState.PAUSED_BUDGET and not (
            body.blocker_group_key and body.blocker_group_key.strip()
        ):
            # A budget pause without a group key could never be bulk-unblocked.
            raise HTTPException(
                status_code=422, detail="blocker_group_key is required for paused_budget"
            )
        result = await _call(
            state_machine.transition_task,
            task.id,
            body.state,
            change_summary=body.change_summary,
            result_summary=body.result_summary,
            blocker_group_key=body.blocker_group_key,
        )
        return _task_and_card(result)

    @router.post("/factory/tasks/{task_id}/dispatch-plain")
    async def dispatch_plain(
        request: Request, task_id: str, body: DispatchPlainRequest | None = None
    ) -> dict[str, Any]:
        owner = _owner(request)
        task = await _owned_task(task_id, owner)
        options = body or DispatchPlainRequest()
        await _require_owned_session(options.worker_session_id, owner)
        if plain_dispatcher is None:
            result = await _call(
                state_machine.transition_task,
                task.id,
                TaskLifecycleState.RUNNING,
                change_summary=f"Started: {task.title}",
                worker_session_id=options.worker_session_id,
                host_id=options.host_id,
            )
            return _task_and_card(result)
        request.app.state.omni_agents_loop = asyncio.get_running_loop()
        dispatched = await _call(
            plain_dispatcher.dispatch,
            task.id,
            owner_user_id=owner,
            worker_session_id=options.worker_session_id,
            host_id=options.host_id,
        )
        return _task_and_card(dispatched)

    # ── Hand-offs ──────────────────────────────────────

    @router.post("/factory/tasks/{task_id}/handoffs", status_code=201)
    async def create_handoff(
        request: Request, task_id: str, body: CreateHandoffRequest
    ) -> dict[str, Any]:
        task = await _owned_task(task_id, _owner(request))
        handoff, card = await _call(
            state_machine.create_handoff,
            task.id,
            body.target_agent_id,
            target_ticket_id=body.target_ticket_id,
        )
        return {"handoff": _dump(handoff), "progress_card": _dump(card)}

    @router.patch("/factory/handoffs/{handoff_id}")
    async def transition_handoff(
        request: Request, handoff_id: str, body: TransitionHandoffRequest
    ) -> dict[str, Any]:
        owned = await _owned_handoff(handoff_id, _owner(request))
        handoff, card = await _call(
            state_machine.transition_handoff,
            owned.id,
            body.state,
            result_summary=body.result_summary,
        )
        return {"handoff": _dump(handoff), "progress_card": _dump(card)}

    # ── Needs you ──────────────────────────────────────

    @router.get("/needs-you")
    async def list_needs_you(
        request: Request,
        agent_id: Annotated[Id | None, Query()] = None,
        task_id: Annotated[Id | None, Query()] = None,
        requester_session_id: Annotated[Id | None, Query()] = None,
        status: NeedsYouStatus = NeedsYouStatus.OPEN,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
        cursor: Annotated[str | None, Query(max_length=_MAX_CURSOR_CHARS)] = None,
    ) -> dict[str, Any]:
        owner = _owner(request)
        active = (
            await asyncio.to_thread(active_agent_ids, owner)
            if active_agent_ids is not None
            else None
        )
        try:
            feed = await asyncio.to_thread(
                store.list_needs_you_feed,
                owner,
                agent_id=agent_id,
                task_id=task_id,
                requester_session_id=requester_session_id,
                active_agent_ids=active,
                status=status,
                limit=limit,
                cursor=cursor,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "items": [_dump(item) for item in feed.items],
            "systemic_banners": [_dump(banner) for banner in feed.systemic_banners],
            # A banner is one entry however many tasks it pauses.
            "open_count": len(feed.items) + len(feed.systemic_banners),
            "next_cursor": feed.next_cursor,
        }

    @router.post("/needs-you/{item_id}/answer")
    async def answer_needs_you(
        request: Request, item_id: str, body: AnswerNeedsYouRequest
    ) -> dict[str, Any]:
        owner = _owner(request)
        item_id = _path_id(item_id)
        answer = body.normalized()
        existing = await _call(store.get_needs_you_item, item_id)
        if existing is None or existing.owner_user_id != owner:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        if existing.item_kind is NeedsYouItemKind.DELETE_CONFIRMATION:
            # Marking it answered here would leave the deletion neither done nor kept.
            raise HTTPException(
                status_code=409, detail="Answer a deletion at /v1/delete-confirmations/{id}"
            )
        item = await _call(store.answer_needs_you_item, item_id, answer)
        if prompt_answer_sink is not None and existing.session_id is not None:
            # Deliver the answer to the waiting session before the task resumes.
            await asyncio.to_thread(
                prompt_answer_sink, existing.session_id, existing.prompt_ref, answer
            )
        task: TaskLifecycle | None = None
        card: ProgressCardPayload | None = None
        if existing.task_id is not None:
            task, card = await _resume_if_unblocked(existing.task_id, owner)
        return {"item": _dump(item), "task": _dump(task), "progress_card": _dump(card)}

    async def _resume_if_unblocked(
        task_id: str, owner: str
    ) -> tuple[TaskLifecycle | None, ProgressCardPayload | None]:
        """Return a task waiting only on answered items to ``running``."""
        task = await _call(store.get_task, task_id)
        if task is None or task.owner_user_id != owner:
            return None, None
        if task.state != TaskLifecycleState.WAITING_ON_USER:
            return task, None
        remaining = await _call(store.list_needs_you_feed, owner, task_id=task_id)
        if remaining.items or remaining.next_cursor is not None:
            return task, None
        try:
            return await asyncio.to_thread(
                state_machine.transition_task,
                task_id,
                TaskLifecycleState.RUNNING,
                change_summary="Resumed after your answer",
            )
        except InvalidTransitionError:
            # Another writer moved the task meanwhile; report where it is now.
            return await _call(store.get_task, task_id), None

    @router.post("/needs-you/bulk-unblock")
    async def bulk_unblock(request: Request, body: BulkUnblockRequest) -> dict[str, Any]:
        result = await _call(
            state_machine.bulk_unblock, owner_user_id=_owner(request), group_key=body.group_key
        )
        return dataclasses.asdict(result)

    # ── System notices ─────────────────────────────────

    @router.get("/system-notices")
    async def list_system_notices(
        request: Request,
        status: SystemNoticeStatus = SystemNoticeStatus.ACTIVE,
        agent_id: Annotated[Id | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
        cursor: Annotated[str | None, Query(max_length=_MAX_CURSOR_CHARS)] = None,
    ) -> dict[str, Any]:
        owner = _owner(request)
        try:
            notices, next_cursor = await asyncio.to_thread(
                store.list_system_notices,
                owner,
                status=status,
                agent_id=agent_id,
                limit=limit,
                cursor=cursor,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"notices": [_dump(notice) for notice in notices], "next_cursor": next_cursor}

    @router.post("/system-notices/{notice_id}/dismiss")
    async def dismiss_system_notice(request: Request, notice_id: str) -> dict[str, Any]:
        owner = _owner(request)
        notice_id = _path_id(notice_id)

        def dismiss_owned(session: Session) -> SystemNotice | None:
            # Check the owner and dismiss in one transaction, so no other owner's
            # notice is ever written.
            row = session.get(SqlOmniSystemNotice, (current_workspace_id(), notice_id))
            if row is None or row.owner_user_id != owner:
                return None
            if row.status == NOTICE_STATUS.encode(SystemNoticeStatus.ACTIVE):
                row.status = NOTICE_STATUS.encode(SystemNoticeStatus.DISMISSED)
                row.resolved_at = row.updated_at = store.now()
            return to_record(SystemNotice, row, NOTICE_CODECS)

        notice = await _call(store.run_write, "dismiss_owned_notice", dismiss_owned)
        if notice is None:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        return {"notice": _dump(notice)}

    return router
