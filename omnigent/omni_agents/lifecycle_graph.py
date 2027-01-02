"""The typed lifecycle graphs for tasks and hand-offs, and the pure checks around them."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from omnigent.omni_agents.models import (
    TERMINAL_TASK_STATES,
    HandoffState,
    SubtaskRole,
    SubtaskStep,
    TaskLifecycle,
    TaskLifecycleState,
)

_State = TaskLifecycleState

# Changes out of each state. A non-terminal state may also stay put to report progress,
# and any non-terminal state may be explicitly finished (done or canceled).
TASK_TRANSITIONS: dict[TaskLifecycleState, frozenset[TaskLifecycleState]] = {
    _State.QUEUED: frozenset(
        {_State.RUNNING, _State.WAITING_ON_DEPENDENCY, _State.PAUSED_BUDGET, _State.STUCK}
        | {_State.DONE, _State.CANCELED}
    ),
    _State.RUNNING: frozenset(
        {_State.QUEUED, _State.WAITING_ON_USER, _State.WAITING_ON_DEPENDENCY}
        | {_State.PAUSED_BUDGET, _State.STUCK, _State.DONE, _State.CANCELED}
    ),
    _State.WAITING_ON_USER: frozenset(
        {
            _State.RUNNING,
            _State.QUEUED,
            _State.PAUSED_BUDGET,
            _State.STUCK,
            _State.DONE,
            _State.CANCELED,
        }
    ),
    _State.WAITING_ON_DEPENDENCY: frozenset(
        {
            _State.RUNNING,
            _State.QUEUED,
            _State.PAUSED_BUDGET,
            _State.STUCK,
            _State.DONE,
            _State.CANCELED,
        }
    ),
    _State.PAUSED_BUDGET: frozenset({_State.QUEUED, _State.DONE, _State.CANCELED}),
    _State.STUCK: frozenset(
        {_State.QUEUED, _State.RUNNING, _State.PAUSED_BUDGET, _State.DONE, _State.CANCELED}
    ),
    _State.DONE: frozenset(),
    _State.CANCELED: frozenset(),
}
# States a systemic blocker holds tasks in until a bulk unblock.
BLOCKED_TASK_STATES = frozenset({_State.PAUSED_BUDGET, _State.STUCK})

_Handoff = HandoffState
# A hand-off may be dispatched again (a retry) until it reaches a terminal state.
HANDOFF_TRANSITIONS: dict[HandoffState, frozenset[HandoffState]] = {
    _Handoff.DISPATCHED: frozenset(_Handoff),
    _Handoff.ACCEPTED: frozenset(_Handoff) - {_Handoff.ACCEPTED},
    _Handoff.RUNNING: frozenset(_Handoff) - {_Handoff.ACCEPTED},
    _Handoff.COMPLETED: frozenset(),
    _Handoff.FAILED: frozenset(),
    _Handoff.CANCELED: frozenset(),
}

RESTATEMENT_ERROR = (
    "A lone sub-task restates its parent: do the work on the parent task, file at least "
    "2 distinct steps, or delegate it to another agent"
)


class InvalidTransitionError(ValueError):
    """A requested state change is not an edge of the lifecycle graph."""


def is_valid_task_transition(current: TaskLifecycleState, new: TaskLifecycleState) -> bool:
    if current == new:
        return current not in TERMINAL_TASK_STATES
    return new in TASK_TRANSITIONS[current]


def is_valid_handoff_transition(current: HandoffState, new: HandoffState) -> bool:
    return new in HANDOFF_TRANSITIONS[current]


def progress_card_hash(
    state: TaskLifecycleState, change_summary: str, result_summary: str | None
) -> str:
    """The digest of what a progress card shows, so identical cards are never re-sent."""
    content = "\x1f".join((str(state), change_summary, result_summary or ""))
    return hashlib.sha256(content.encode()).hexdigest()


def check_subtask_step(
    step: SubtaskStep | None,
    *,
    parent: TaskLifecycle,
    child_agent_id: str,
    siblings: Sequence[TaskLifecycle],
) -> None:
    """Reject a child sub-task whose declared structure does not make it a distinct step.

    :param siblings: The parent's existing steps.
    :raises ValueError: When *step* is missing, reuses a sibling's or the parent's key,
        delegates to the parent's own agent, or is a lone step of a one-step plan.
    """
    if step is None:
        raise ValueError("A sub-task needs step metadata: step_key, role and planned_step_count")
    if step.step_key == parent.step_key:
        raise ValueError(f"Sub-task step_key {step.step_key!r} restates its parent's step")
    if any(sibling.step_key == step.step_key for sibling in siblings):
        raise ValueError(f"Duplicate sub-task step_key {step.step_key!r} under this parent")
    if step.role is SubtaskRole.DELEGATED_OWNER:
        if child_agent_id == parent.agent_id:
            raise ValueError("A delegated sub-task must go to a different agent than its parent")
        return
    if not siblings and step.planned_step_count < 2:
        raise ValueError(RESTATEMENT_ERROR)


def require_task_transition(current: TaskLifecycleState, new: TaskLifecycleState) -> None:
    if not is_valid_task_transition(current, new):
        raise InvalidTransitionError(f"task cannot move from {current} to {new}")
