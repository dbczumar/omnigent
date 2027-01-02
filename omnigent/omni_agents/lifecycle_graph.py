"""The typed lifecycle graphs for tasks and hand-offs, and the pure checks around them."""

from __future__ import annotations

import hashlib

from omnigent.omni_agents.models import TERMINAL_TASK_STATES, HandoffState, TaskLifecycleState
from omnigent.omni_agents.records import normalized_tokens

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

RESTATEMENT_ERROR = "Child sub-task must be a distinct step, not a restatement of its parent"
# Word overlap (Jaccard) at which a lone step counts as its parent reworded.
_RESTATEMENT_OVERLAP = 0.8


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


def restates_parent(child_title: str, parent_title: str) -> bool:
    """Whether a step's title only repeats (a subset or near-copy of) its parent's."""
    child, parent = normalized_tokens(child_title), normalized_tokens(parent_title)
    if not child or child <= parent:
        return True
    return len(child & parent) / len(child | parent) >= _RESTATEMENT_OVERLAP


def require_task_transition(current: TaskLifecycleState, new: TaskLifecycleState) -> None:
    if not is_valid_task_transition(current, new):
        raise InvalidTransitionError(f"task cannot move from {current} to {new}")
