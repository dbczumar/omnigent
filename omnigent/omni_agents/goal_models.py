"""First-class typed Goal dataclasses, constants, validators, and access-control helpers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.server.auth import (
    LEVEL_MANAGE,
    LEVEL_READ,
    level_satisfies,
)
from omnigent.util.uuid import InvalidUuidError, normalize_uuid

GoalStatus = Literal["active", "achieved", "paused", "archived"]
GoalPriority = Literal["urgent", "high", "normal", "low"]
GoalCreatedBy = Literal["user", "agent"]

GOAL_TITLE_MAX_CHARS = 256
GOAL_DESCRIPTION_MAX_CHARS = 16_384

GOAL_LIST_DEFAULT_LIMIT = 100
GOAL_LIST_MAX_LIMIT = 200

# Bounds every ``IN (...)`` list so statements stay well below SQLite's bind-variable limit.
GOAL_ID_BATCH_SIZE = 200

# Ticket stage classification used for indexed bulk goal counts.
DONE_STAGE_IDS: frozenset[str] = frozenset({"done", "completed", "closed"})
# Stages that are neither work to do nor work finished, so they count toward neither.
DROPPED_STAGE_IDS: frozenset[str] = frozenset({"dropped", "cancelled", "canceled"})
NEEDS_YOU_STAGE_IDS: frozenset[str] = frozenset(
    {"review", "needs_you", "waiting", "blocked", "approval"}
)

# Pauses one scheduled task for ``actor_user_id``; returns whether it paused the task.
PauseScheduledTask = Callable[[str, str | None], bool]


class _UnsetType:
    """Sentinel distinguishing omitted optional update fields from explicit ``None``."""


_UNSET = _UnsetType()


@dataclass(frozen=True)
class GoalCounts:
    """Aggregated work counts for one goal, computed via indexed ``GROUP BY`` queries."""

    active_tasks: int = 0
    done_tasks: int = 0
    needs_you_count: int = 0
    projects_count: int = 0


@dataclass(frozen=True)
class Goal:
    """A first-class outcome container scoped to an Omni Agent or personal cross-agent."""

    id: str
    agent_id: str | None
    owner_user_id: str | None
    title: str
    description: str | None
    status: GoalStatus
    priority: GoalPriority
    target_date: int | None
    created_by: GoalCreatedBy
    created_at: int
    updated_at: int
    counts: GoalCounts = field(default_factory=GoalCounts)


@dataclass(frozen=True)
class GoalPage:
    """One keyset page of goals; pass ``next_cursor`` back as ``cursor`` for the next page."""

    goals: list[Goal]
    has_more: bool = False
    next_cursor: str | None = None


@dataclass(frozen=True)
class GoalDeleteResult:
    """Outcome of deleting a goal; linked work items are unlinked, never deleted."""

    id: str
    deleted: bool
    unlinked_tasks: int
    unlinked_projects: int
    unlinked_automations: int


@dataclass(frozen=True)
class AgentGoalAccess:
    """Caller's resolved access level on an owning Omni Agent."""

    agent_id: str
    agent_name: str | None
    level: int
    is_owner: bool
    is_shared: bool = False


def can_read_agent_goals(access: AgentGoalAccess) -> bool:
    """Return whether *access* allows viewing an agent's goals."""
    return access.is_owner or level_satisfies(access.level, LEVEL_READ)


def can_write_agent_goals(access: AgentGoalAccess) -> bool:
    """Return whether *access* allows creating, updating, or deleting an agent's goals.

    Private agent owners have full CRUD. On shared agents, Managers
    (``LEVEL_MANAGE``) and owners have full CRUD, while Editors (``LEVEL_EDIT``)
    and Viewers can read goals and link tasks without mutating shared goals.
    """
    return access.is_owner or level_satisfies(access.level, LEVEL_MANAGE)


def can_manage_personal_goal(goal: Goal, user_id: str | None) -> bool:
    """Return whether *user_id* may modify a personal goal.

    Personal goals are owner-only. With auth disabled (``user_id`` is ``None``)
    every goal is open. An authenticated caller never matches an ownerless goal,
    so ``owner_user_id is None`` is not a wildcard.
    """
    if user_id is None:
        return True
    return goal.owner_user_id is not None and goal.owner_user_id == user_id


def can_read_personal_goal(goal: Goal, user_id: str | None) -> bool:
    """Return whether *user_id* may view a personal goal; personal goals are owner-only."""
    return can_manage_personal_goal(goal, user_id)


def require_agent_goal_read(access: AgentGoalAccess | None) -> AgentGoalAccess:
    """Assert the caller may read goals for an agent."""
    if access is None or not can_read_agent_goals(access):
        raise OmnigentError(
            "You do not have permission to view goals for this agent",
            code=ErrorCode.FORBIDDEN,
        )
    return access


def require_agent_goal_write(access: AgentGoalAccess | None) -> AgentGoalAccess:
    """Assert the caller may mutate goals for an agent."""
    if access is None or not can_write_agent_goals(access):
        raise OmnigentError(
            "Manager access is required to modify goals on this agent",
            code=ErrorCode.FORBIDDEN,
        )
    return access


def require_goal_read_access(
    goal: Goal, *, user_id: str | None, agent_access: AgentGoalAccess | None = None
) -> None:
    """Assert the caller may view *goal* (personal or agent-scoped)."""
    if goal.agent_id is None:
        if not can_read_personal_goal(goal, user_id):
            raise OmnigentError(
                "You do not have permission to view this goal", code=ErrorCode.FORBIDDEN
            )
        return
    require_agent_goal_read(agent_access)


def require_goal_write_access(
    goal: Goal, *, user_id: str | None, agent_access: AgentGoalAccess | None = None
) -> None:
    """Assert the caller may modify or delete *goal* (personal or agent-scoped)."""
    if goal.agent_id is None:
        if not can_manage_personal_goal(goal, user_id):
            raise OmnigentError(
                "Only the owner can modify this personal goal", code=ErrorCode.FORBIDDEN
            )
        return
    require_agent_goal_write(agent_access)


def _normalize_id(value: str, *, field_name: str) -> str:
    try:
        normalized = normalize_uuid(value)
    except InvalidUuidError as exc:
        msg = f"Invalid {field_name}: {value!r}"
        raise OmnigentError(msg, code=ErrorCode.INVALID_INPUT) from exc
    if normalized is None:
        msg = f"Invalid {field_name}: {value!r}"
        raise OmnigentError(msg, code=ErrorCode.INVALID_INPUT)
    return normalized


def _validate_title(title: str) -> str:
    cleaned = title.strip()
    if not cleaned:
        raise OmnigentError("Goal title must not be empty", code=ErrorCode.INVALID_INPUT)
    if len(cleaned) > GOAL_TITLE_MAX_CHARS:
        raise OmnigentError(
            f"Goal title exceeds {GOAL_TITLE_MAX_CHARS} characters", code=ErrorCode.INVALID_INPUT
        )
    return cleaned


def _validate_description(description: str | None) -> str | None:
    if description is not None and len(description) > GOAL_DESCRIPTION_MAX_CHARS:
        raise OmnigentError(
            f"Goal description exceeds {GOAL_DESCRIPTION_MAX_CHARS} characters",
            code=ErrorCode.INVALID_INPUT,
        )
    return description


def _validate_target_date(value: object) -> int | None:
    # The column stores an epoch int; a string would be persisted as-is, so reject it here.
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("target_date must be an integer epoch timestamp")
    return value


def _encode_enum(fn: object, value: str) -> int:
    try:
        return cast(int, fn(value))  # type: ignore[operator]
    except ValueError as exc:
        raise OmnigentError(str(exc), code=ErrorCode.INVALID_INPUT) from exc


def _clamp_limit(limit: int) -> int:
    return max(1, min(int(limit), GOAL_LIST_MAX_LIMIT))


def _id_batches(ids: Sequence[str]) -> list[list[str]]:
    unique_ids = list(dict.fromkeys(ids))
    return [
        unique_ids[start : start + GOAL_ID_BATCH_SIZE]
        for start in range(0, len(unique_ids), GOAL_ID_BATCH_SIZE)
    ]
