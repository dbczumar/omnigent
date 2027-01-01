"""Omni Agents orchestration core: typed task and hand-off lifecycles, system notices,
and the unified "Needs you" feed.

The dependency is one-way: this package may import ``omnigent.factory`` (the
reconciler subclasses Factory's extension base class), and ``omnigent.factory``
never imports ``omnigent.omni_agents``.
"""

from omnigent.omni_agents.models import (
    TERMINAL_TASK_STATES,
    BulkUnblockResult,
    HandoffRecord,
    HandoffState,
    NeedsYouFeed,
    NeedsYouItem,
    NeedsYouItemKind,
    NeedsYouStatus,
    ProgressCardPayload,
    SystemicBanner,
    SystemNotice,
    SystemNoticeKind,
    SystemNoticeStatus,
    TaskLifecycle,
    TaskLifecycleState,
    TaskPage,
)
from omnigent.omni_agents.state_machine import InvalidTransitionError, TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore

__all__ = [
    "TERMINAL_TASK_STATES",
    "BulkUnblockResult",
    "HandoffRecord",
    "HandoffState",
    "InvalidTransitionError",
    "NeedsYouFeed",
    "NeedsYouItem",
    "NeedsYouItemKind",
    "NeedsYouStatus",
    "ProgressCardPayload",
    "SqlAlchemyOmniOrchestrationStore",
    "SystemNotice",
    "SystemNoticeKind",
    "SystemNoticeStatus",
    "SystemicBanner",
    "TaskLifecycle",
    "TaskLifecycleState",
    "TaskPage",
    "TaskStateMachine",
]
