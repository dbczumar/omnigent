"""Typed orchestration records: task lifecycles, hand-offs, system notices, and the feed.

These are the contract the store returns and the state machine, routes, and the
Factory extension consume. The string values are the API names; storage maps them
to the stable codes in ``omnigent.db.omni_agents_models``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class TaskLifecycleState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_ON_USER = "waiting_on_user"
    WAITING_ON_DEPENDENCY = "waiting_on_dependency"
    PAUSED_BUDGET = "paused_budget"
    STUCK = "stuck"
    DONE = "done"
    CANCELED = "canceled"


TERMINAL_TASK_STATES = frozenset({TaskLifecycleState.DONE, TaskLifecycleState.CANCELED})


class TaskPriority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class TaskFormFactor(StrEnum):
    TASK = "task"
    PLAN = "plan"
    PROJECT = "project"


class ExecutionMode(StrEnum):
    # An ephemeral worker session runs the task and reports its result directly.
    DIRECT_WORKER = "direct_worker"
    DELEGATED_HANDOFF = "delegated_handoff"
    SCHEDULED = "scheduled"


class SubtaskRole(StrEnum):
    """How a child sub-task relates to its parent, declared by whoever files it."""

    # One of several concrete steps that together make up the parent.
    DISTINCT_STEP = "distinct_step"
    # The parent's work handed to a different agent, so it may be the only step.
    DELEGATED_OWNER = "delegated_owner"


#: Longest ``step_key`` a sub-task may carry.
SUBTASK_STEP_KEY_MAX_CHARS = 64
_STEP_KEY_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")


@dataclass(frozen=True)
class SubtaskStep:
    """Structural metadata for a child sub-task.

    :param step_key: A short identifier for the step, unique among its siblings, e.g.
        ``"backup_tables"``. Lowercase letters, digits, ``_`` and ``-``.
    :param role: How the step relates to its parent.
    :param planned_step_count: How many steps the parent is split into in total.
    """

    step_key: str
    role: SubtaskRole = SubtaskRole.DISTINCT_STEP
    planned_step_count: int = 2

    def __post_init__(self) -> None:
        key = self.step_key
        if not 1 <= len(key) <= SUBTASK_STEP_KEY_MAX_CHARS or not set(key) <= _STEP_KEY_CHARS:
            raise ValueError(
                f"step_key must be 1..{SUBTASK_STEP_KEY_MAX_CHARS} lowercase letters, "
                "digits, '_' or '-'"
            )
        object.__setattr__(self, "role", SubtaskRole(self.role))
        if isinstance(self.planned_step_count, bool) or self.planned_step_count < 1:
            raise ValueError("planned_step_count must be a positive integer")


class TaskSourceKind(StrEnum):
    USER = "user"
    AGENT = "agent"
    SCHEDULE = "schedule"
    HANDOFF = "handoff"
    EXTERNAL = "external"


class HandoffState(StrEnum):
    DISPATCHED = "dispatched"
    ACCEPTED = "accepted"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


TERMINAL_HANDOFF_STATES = frozenset(
    {HandoffState.COMPLETED, HandoffState.FAILED, HandoffState.CANCELED}
)
OPEN_HANDOFF_STATES = frozenset(HandoffState) - TERMINAL_HANDOFF_STATES


class SystemNoticeKind(StrEnum):
    BUDGET_EXHAUSTED = "budget_exhausted"
    AUTH_EXPIRED = "auth_expired"
    HOST_OFFLINE = "host_offline"
    RATE_LIMITED = "rate_limited"
    HARNESS_UNAVAILABLE = "harness_unavailable"


class SystemNoticeSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class SystemNoticeStatus(StrEnum):
    ACTIVE = "active"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class NoticeActionKind(StrEnum):
    BULK_UNBLOCK = "bulk_unblock"
    REAUTHENTICATE = "reauthenticate"
    OPEN_SETTINGS = "open_settings"


#: In-app route where users sign in to or configure external service integrations.
IN_APP_SIGN_IN_PATH = "/settings/integrations"


def banner_action_link(
    action_kind: NoticeActionKind | None,
) -> tuple[str | None, str | None]:
    """Return ``(action_label, action_url)`` for in-app navigation notice actions."""
    if action_kind is NoticeActionKind.REAUTHENTICATE:
        return "Sign in", IN_APP_SIGN_IN_PATH
    if action_kind is NoticeActionKind.OPEN_SETTINGS:
        return "Open settings", IN_APP_SIGN_IN_PATH
    return None, None


class NeedsYouItemKind(StrEnum):
    QUESTION = "question"
    APPROVAL = "approval"
    ELICITATION = "elicitation"
    REVIEW = "review"
    SYSTEMIC_BLOCKER = "systemic_blocker"
    #: An agent asked to delete something shared; nothing is deleted until the owner approves.
    DELETE_CONFIRMATION = "delete_confirmation"


class NeedsYouStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    CLEARED = "cleared"


@dataclass(frozen=True)
class TaskLifecycle:
    """One task and its lifecycle state. Times are Unix epoch seconds."""

    id: str
    agent_id: str
    project_id: str
    owner_user_id: str
    state: TaskLifecycleState
    title: str
    change_summary: str
    last_progress_at: int
    created_at: int
    updated_at: int
    description: str | None = None
    priority: TaskPriority = TaskPriority.NORMAL
    form_factor: TaskFormFactor = TaskFormFactor.TASK
    execution_mode: ExecutionMode = ExecutionMode.DIRECT_WORKER
    ticket_id: str | None = None
    parent_task_id: str | None = None
    # The sub-task's key among its parent's steps, or None for a top-level task.
    step_key: str | None = None
    goal_id: str | None = None
    result_summary: str | None = None
    source_kind: TaskSourceKind | None = None
    source_url: str | None = None
    requester_session_id: str | None = None
    worker_session_id: str | None = None
    host_id: str | None = None
    blocker_group_key: str | None = None
    # Hex SHA-256 of the last progress card emitted, or None before the first.
    last_card_hash: str | None = None
    # Automatic restarts after a stall; the reconciler restarts a task at most once.
    stall_restart_count: int = 0


@dataclass(frozen=True)
class TaskPage:
    """One page of tasks, most recently updated first.

    ``next_cursor`` is None only when no rows remain. A page may hold fewer than
    the limit with a cursor when a filter rejected many rows within one read budget.
    """

    tasks: list[TaskLifecycle]
    next_cursor: str | None = None


@dataclass(frozen=True)
class HandoffRecord:
    id: str
    source_task_id: str
    source_agent_id: str
    target_agent_id: str
    state: HandoffState
    dispatched_at: int
    last_heartbeat_at: int
    updated_at: int
    retry_count: int = 0
    target_ticket_id: str | None = None
    result_summary: str | None = None


@dataclass(frozen=True)
class SystemNotice:
    id: str
    owner_user_id: str
    notice_kind: SystemNoticeKind
    group_key: str
    severity: SystemNoticeSeverity
    status: SystemNoticeStatus
    title: str
    message: str
    created_at: int
    updated_at: int
    agent_id: str | None = None
    action_kind: NoticeActionKind | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    resolved_at: int | None = None


@dataclass(frozen=True)
class NeedsYouItem:
    id: str
    owner_user_id: str
    item_kind: NeedsYouItemKind
    status: NeedsYouStatus
    title: str
    body: str
    created_at: int
    updated_at: int
    agent_id: str | None = None
    task_id: str | None = None
    session_id: str | None = None
    requester_session_id: str | None = None
    group_key: str | None = None
    prompt_ref: str | None = None
    options: Any = field(default_factory=list)
    answer: Any = None
    resolved_at: int | None = None


@dataclass(frozen=True)
class SystemicBanner:
    """Every open item and paused task of one systemic condition, shown once."""

    group_key: str
    title: str
    message: str
    affected_task_ids: list[str]
    affected_count: int
    item_ids: list[str]
    action_kind: NoticeActionKind | None = None
    notice_kind: SystemNoticeKind | None = None
    action_label: str | None = None
    action_url: str | None = None


@dataclass(frozen=True)
class NeedsYouFeed:
    """An owner's open items: lone items, plus one banner per group."""

    items: list[NeedsYouItem]
    systemic_banners: list[SystemicBanner]
    next_cursor: str | None = None


@dataclass(frozen=True)
class ProgressCardPayload:
    """The card posted to the requester when a task's visible state changes."""

    task_id: str
    state: TaskLifecycleState
    change_summary: str
    card_hash: str
    emitted_at: int
    requester_session_id: str | None = None
    result_summary: str | None = None


@dataclass(frozen=True)
class BulkUnblockResult:
    group_key: str
    resumed_task_ids: list[str]
    resolved_notice_ids: list[str]
    cleared_item_ids: list[str]
