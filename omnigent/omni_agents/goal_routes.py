"""REST routes for first-class Omni Agent goals and global cross-agent goals."""

# Omit ``from __future__ import annotations`` so FastAPI evaluates route
# annotations as runtime objects.
import asyncio
from collections.abc import Callable, Sequence
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.goals import (
    _UNSET,
    GOAL_DESCRIPTION_MAX_CHARS,
    GOAL_LIST_DEFAULT_LIMIT,
    GOAL_TITLE_MAX_CHARS,
    AgentGoalAccess,
    Goal,
    GoalCreatedBy,
    GoalDeleteResult,
    GoalPriority,
    GoalStatus,
    GoalStore,
    _UnsetType,
    can_read_agent_goals,
    can_read_personal_goal,
    require_agent_goal_read,
    require_agent_goal_write,
    require_goal_write_access,
)
from omnigent.server.auth import AuthProvider
from omnigent.server.routes._auth_helpers import require_user

# Longest cursor a client may send back; real cursors are about 70 characters.
_GOAL_CURSOR_MAX_CHARS = 256


class GoalAccessResolver(Protocol):
    """Resolves a caller's Omni Agent access for goal CRUD and global listing."""

    def resolve_agent(self, user_id: str | None, agent_id: str) -> AgentGoalAccess | None: ...

    def list_accessible_agents(self, user_id: str | None) -> Sequence[AgentGoalAccess]: ...


class GoalView(BaseModel):
    """Serialized goal returned by all Goal REST endpoints."""

    id: str
    agent_id: str | None = None
    agent_name: str | None = None
    owner_user_id: str | None = None
    title: str
    description: str | None = None
    status: GoalStatus
    priority: GoalPriority
    target_date: int | None = None
    created_by: GoalCreatedBy
    created_at: int
    updated_at: int
    active_tasks: int = 0
    done_tasks: int = 0
    needs_you_count: int = 0
    projects_count: int = 0


class GoalListResponse(BaseModel):
    """Standard list envelope for goal collections."""

    object: Literal["list"] = "list"
    data: list[GoalView]
    has_more: bool = False
    next_cursor: str | None = None


class GoalDeleteView(BaseModel):
    """Result of deleting a goal and unlinking its associated work items."""

    id: str
    deleted: bool = True
    unlinked_tasks: int = 0
    unlinked_projects: int = 0
    unlinked_automations: int = 0


class AgentGoalCreateRequest(BaseModel):
    """Request body for ``POST /v1/omni-agents/{agent_id}/goals``."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=GOAL_TITLE_MAX_CHARS)
    description: str | None = Field(default=None, max_length=GOAL_DESCRIPTION_MAX_CHARS)
    status: GoalStatus = "active"
    priority: GoalPriority = "normal"
    target_date: int | None = None
    created_by: GoalCreatedBy = "user"


class GlobalGoalCreateRequest(BaseModel):
    """Request body for ``POST /v1/goals`` (personal or agent-scoped)."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=GOAL_TITLE_MAX_CHARS)
    description: str | None = Field(default=None, max_length=GOAL_DESCRIPTION_MAX_CHARS)
    agent_id: str | None = None
    status: GoalStatus = "active"
    priority: GoalPriority = "normal"
    target_date: int | None = None
    created_by: GoalCreatedBy = "user"


class GoalUpdateRequest(BaseModel):
    """Request body for ``PATCH /v1/goals/{goal_id}``."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=GOAL_TITLE_MAX_CHARS)
    description: str | None = Field(default=None, max_length=GOAL_DESCRIPTION_MAX_CHARS)
    status: GoalStatus | None = None
    priority: GoalPriority | None = None
    target_date: int | None = None
    agent_id: str | None = None


def _to_goal_view(goal: Goal, *, agent_name: str | None = None) -> GoalView:
    return GoalView(
        id=goal.id,
        agent_id=goal.agent_id,
        agent_name=agent_name,
        owner_user_id=goal.owner_user_id,
        title=goal.title,
        description=goal.description,
        status=goal.status,
        priority=goal.priority,
        target_date=goal.target_date,
        created_by=goal.created_by,
        created_at=goal.created_at,
        updated_at=goal.updated_at,
        active_tasks=goal.counts.active_tasks,
        done_tasks=goal.counts.done_tasks,
        needs_you_count=goal.counts.needs_you_count,
        projects_count=goal.counts.projects_count,
    )


def _to_delete_view(result: GoalDeleteResult) -> GoalDeleteView:
    return GoalDeleteView(
        id=result.id,
        deleted=result.deleted,
        unlinked_tasks=result.unlinked_tasks,
        unlinked_projects=result.unlinked_projects,
        unlinked_automations=result.unlinked_automations,
    )


def _caller_can_read_goal(
    goal: Goal, *, user_id: str | None, agent_access: AgentGoalAccess | None
) -> bool:
    if goal.agent_id is None:
        return can_read_personal_goal(goal, user_id)
    return agent_access is not None and can_read_agent_goals(agent_access)


def create_omni_goals_router(
    auth_provider: AuthProvider | None,
    *,
    goal_store_getter: Callable[[], GoalStore],
    access_resolver: GoalAccessResolver,
    enabled_for: Callable[[str | None], bool] | None = None,
) -> APIRouter:
    """Create the ``/v1`` router exposing agent-scoped and global goal endpoints.

    :param enabled_for: Whether the Factory feature is on for a caller. When given
        and it answers ``False``, every goal route answers 404, as Factory's routes do.
    """
    router = APIRouter(prefix="/v1", tags=["goals"])

    async def _require_enabled(user_id: str | None) -> None:
        if enabled_for is None:
            return
        if not await asyncio.to_thread(enabled_for, user_id):
            raise OmnigentError("Goal not found", code=ErrorCode.NOT_FOUND)

    async def _accessible_project_ids(user_id: str | None) -> list[str]:
        accessible = await asyncio.to_thread(access_resolver.list_accessible_agents, user_id)
        return [entry.agent_id for entry in accessible]

    async def _load_goal_for_caller(
        goal_id: str, *, user_id: str | None, store: GoalStore
    ) -> tuple[Goal, AgentGoalAccess | None]:
        """Load a goal the caller can read, or answer 404 so its existence is not revealed."""
        existing = await asyncio.to_thread(store.get_goal, goal_id, include_counts=False)
        access: AgentGoalAccess | None = None
        if existing is not None and existing.agent_id is not None:
            access = await asyncio.to_thread(
                access_resolver.resolve_agent, user_id, existing.agent_id
            )
        if existing is None or not _caller_can_read_goal(
            existing, user_id=user_id, agent_access=access
        ):
            raise OmnigentError("Goal not found", code=ErrorCode.NOT_FOUND)
        return existing, access

    @router.get("/omni-agents/{agent_id}/goals", response_model=GoalListResponse)
    async def list_agent_goals(
        agent_id: str,
        request: Request,
        status: Annotated[GoalStatus | None, Query()] = None,
        include_archived: Annotated[bool, Query()] = False,
        limit: Annotated[int, Query()] = GOAL_LIST_DEFAULT_LIMIT,
        cursor: Annotated[str | None, Query(max_length=_GOAL_CURSOR_MAX_CHARS)] = None,
    ) -> GoalListResponse:
        user_id = require_user(request, auth_provider)
        await _require_enabled(user_id)
        access = await asyncio.to_thread(access_resolver.resolve_agent, user_id, agent_id)
        resolved = require_agent_goal_read(access)
        store = goal_store_getter()
        accessible_ids = await _accessible_project_ids(user_id)
        page = await asyncio.to_thread(
            store.list_agent_goals_page,
            resolved.agent_id,
            status=status,
            include_archived=include_archived,
            accessible_project_ids=accessible_ids,
            limit=limit,
            cursor=cursor,
        )
        return GoalListResponse(
            data=[_to_goal_view(g, agent_name=resolved.agent_name) for g in page.goals],
            has_more=page.has_more,
            next_cursor=page.next_cursor,
        )

    @router.post("/omni-agents/{agent_id}/goals", response_model=GoalView, status_code=201)
    async def create_agent_goal(
        agent_id: str,
        body: AgentGoalCreateRequest,
        request: Request,
    ) -> GoalView:
        user_id = require_user(request, auth_provider)
        await _require_enabled(user_id)
        access = await asyncio.to_thread(access_resolver.resolve_agent, user_id, agent_id)
        resolved = require_agent_goal_write(access)
        store = goal_store_getter()
        goal = await asyncio.to_thread(
            store.create_goal,
            title=body.title,
            agent_id=resolved.agent_id,
            owner_user_id=user_id,
            description=body.description,
            status=body.status,
            priority=body.priority,
            target_date=body.target_date,
            created_by=body.created_by,
        )
        return _to_goal_view(goal, agent_name=resolved.agent_name)

    @router.get("/goals", response_model=GoalListResponse)
    async def list_global_goals(
        request: Request,
        status: Annotated[GoalStatus | None, Query()] = None,
        include_archived: Annotated[bool, Query()] = False,
        limit: Annotated[int, Query()] = GOAL_LIST_DEFAULT_LIMIT,
        cursor: Annotated[str | None, Query(max_length=_GOAL_CURSOR_MAX_CHARS)] = None,
    ) -> GoalListResponse:
        user_id = require_user(request, auth_provider)
        await _require_enabled(user_id)
        accessible = await asyncio.to_thread(access_resolver.list_accessible_agents, user_id)
        agent_names = {entry.agent_id: entry.agent_name for entry in accessible}
        store = goal_store_getter()
        page = await asyncio.to_thread(
            store.list_global_goals_page,
            user_id=user_id,
            accessible_agent_ids=list(agent_names.keys()),
            status=status,
            include_archived=include_archived,
            accessible_project_ids=list(agent_names.keys()),
            limit=limit,
            cursor=cursor,
        )
        return GoalListResponse(
            data=[
                _to_goal_view(
                    g,
                    agent_name=agent_names.get(g.agent_id) if g.agent_id is not None else None,
                )
                for g in page.goals
            ],
            has_more=page.has_more,
            next_cursor=page.next_cursor,
        )

    @router.post("/goals", response_model=GoalView, status_code=201)
    async def create_global_goal(
        body: GlobalGoalCreateRequest,
        request: Request,
    ) -> GoalView:
        user_id = require_user(request, auth_provider)
        await _require_enabled(user_id)
        agent_name: str | None = None
        target_agent_id: str | None = None
        if body.agent_id is not None:
            access = await asyncio.to_thread(access_resolver.resolve_agent, user_id, body.agent_id)
            resolved = require_agent_goal_write(access)
            target_agent_id = resolved.agent_id
            agent_name = resolved.agent_name

        store = goal_store_getter()
        goal = await asyncio.to_thread(
            store.create_goal,
            title=body.title,
            agent_id=target_agent_id,
            owner_user_id=user_id,
            description=body.description,
            status=body.status,
            priority=body.priority,
            target_date=body.target_date,
            created_by=body.created_by,
        )
        return _to_goal_view(goal, agent_name=agent_name)

    @router.patch("/goals/{goal_id}", response_model=GoalView)
    async def update_goal(
        goal_id: str,
        body: GoalUpdateRequest,
        request: Request,
    ) -> GoalView:
        user_id = require_user(request, auth_provider)
        await _require_enabled(user_id)
        store = goal_store_getter()
        existing, current_access = await _load_goal_for_caller(
            goal_id, user_id=user_id, store=store
        )
        require_goal_write_access(existing, user_id=user_id, agent_access=current_access)

        fields = body.model_fields_set
        target_agent_name = current_access.agent_name if current_access is not None else None
        next_agent_id: str | None = None
        owner_update: str | _UnsetType | None = _UNSET
        if "agent_id" in fields:
            if body.agent_id is not None:
                target_access = await asyncio.to_thread(
                    access_resolver.resolve_agent, user_id, body.agent_id
                )
                resolved_target = require_agent_goal_write(target_access)
                target_agent_name = resolved_target.agent_name
                next_agent_id = resolved_target.agent_id
            else:
                target_agent_name = None
                if existing.agent_id is not None:
                    # Detaching hands the goal to the caller as their personal goal, instead of
                    # leaving it owned by whoever created the agent goal.
                    owner_update = user_id

        updated = await asyncio.to_thread(
            store.update_goal,
            goal_id,
            title=body.title if "title" in fields else None,
            description=body.description if "description" in fields else _UNSET,
            status=body.status if "status" in fields else None,
            priority=body.priority if "priority" in fields else None,
            target_date=body.target_date if "target_date" in fields else _UNSET,
            agent_id=next_agent_id if "agent_id" in fields else _UNSET,
            owner_user_id=owner_update,
            expected_agent_id=existing.agent_id,
            actor_user_id=user_id,
        )
        return _to_goal_view(updated, agent_name=target_agent_name)

    @router.delete("/goals/{goal_id}", response_model=GoalDeleteView)
    async def delete_goal(
        goal_id: str,
        request: Request,
    ) -> GoalDeleteView:
        user_id = require_user(request, auth_provider)
        await _require_enabled(user_id)
        store = goal_store_getter()
        existing, current_access = await _load_goal_for_caller(
            goal_id, user_id=user_id, store=store
        )
        require_goal_write_access(existing, user_id=user_id, agent_access=current_access)

        result = await asyncio.to_thread(
            store.delete_goal, goal_id, expected_agent_id=existing.agent_id
        )
        return _to_delete_view(result)

    return router
