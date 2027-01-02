"""Plain-task execution: one ephemeral worker runs a task and reports straight back.

A plain task needs no planner, coordinator, or hand-off chain. The dispatcher starts
a single worker session, marks the task running, and when the worker finishes it
writes the result onto the task in one transition, so the requester sees one
progress card per visible change and nothing else.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from omnigent.omni_agents.lifecycle_graph import InvalidTransitionError, require_task_transition
from omnigent.omni_agents.models import (
    TERMINAL_TASK_STATES,
    ExecutionMode,
    ProgressCardPayload,
    SystemNoticeKind,
    TaskLifecycle,
    TaskLifecycleState,
)
from omnigent.omni_agents.state_machine import TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore

__all__ = [
    "BudgetGuard",
    "PlainTaskDispatcher",
    "ProgressCardSink",
    "WorkerLaunchResult",
    "WorkerLauncher",
]


class BudgetGuard(Protocol):
    """Returns ``(spent_micros, limit_micros)`` if *task*'s agent exceeded its monthly limit."""

    def __call__(self, task: TaskLifecycle) -> tuple[int, int] | None: ...


@dataclass(frozen=True)
class WorkerLaunchResult:
    """The worker session a launcher started for a task, and the host serving it."""

    worker_session_id: str
    host_id: str | None = None
    requester_session_id: str | None = None
    turn_delivered: bool = True
    start_turn: Callable[[], bool | None] | None = None


class WorkerLauncher(Protocol):
    """Starts one ephemeral worker session for *task*."""

    def __call__(self, task: TaskLifecycle) -> WorkerLaunchResult: ...


class ProgressCardSink(Protocol):
    """Posts a progress card for *task* to its requester."""

    def __call__(self, task: TaskLifecycle, card: ProgressCardPayload) -> None: ...


def format_budget_exhausted_message(spent_micros: int, limit_micros: int) -> tuple[str, str]:
    """Build the user-facing title and detail when an agent hits its monthly spend cap."""
    spent_usd = spent_micros / 1_000_000
    limit_usd = limit_micros / 1_000_000
    title = "Monthly spend limit reached"
    message = (
        f"This agent reached its monthly spend limit "
        f"(${spent_usd:.2f} / ${limit_usd:.2f}). Raise the limit in Agent settings "
        f"or wait until next month, then retry."
    )
    return title, message


class PlainTaskDispatcher:
    """Runs plain tasks on one direct worker each, through the state machine."""

    def __init__(
        self,
        state_machine: TaskStateMachine,
        *,
        store: SqlAlchemyOmniOrchestrationStore | None = None,
        worker_launcher: WorkerLauncher | None = None,
        card_sink: ProgressCardSink | None = None,
        budget_guard: BudgetGuard | None = None,
    ) -> None:
        self._state_machine = state_machine
        # The state machine's store is the one every transition commits to.
        self._store = store if store is not None else state_machine.store
        self._worker_launcher = worker_launcher
        self._card_sink = card_sink
        self._budget_guard = budget_guard

    @property
    def can_launch(self) -> bool:
        """Whether this dispatcher can start workers on its own (retries, resumption)."""
        return self._worker_launcher is not None

    def dispatch(
        self,
        task_id: str,
        *,
        owner_user_id: str | None = None,
        worker_session_id: str | None = None,
        host_id: str | None = None,
        allow_restart: bool = False,
        count_stall_restart: bool = False,
        require_turn_delivery: bool = False,
    ) -> tuple[TaskLifecycle, ProgressCardPayload | None]:
        """Start *task_id* on one worker and mark it running.

        A caller that already started the worker passes its ``worker_session_id``;
        otherwise the configured launcher starts one. The task's state is checked
        before any worker starts, so a refused dispatch never leaves an orphan worker.
        An unknown task, or one owned by someone other than *owner_user_id*, raises
        ``KeyError``; a task that cannot start raises ``InvalidTransitionError``.

        :param allow_restart: Replace the worker of a task that is already running.
        :param count_stall_restart: Record this dispatch as the task's automatic restart.
        """
        task = self._store.get_task(task_id)
        if task is None or (owner_user_id is not None and task.owner_user_id != owner_user_id):
            raise KeyError(task_id)
        if task.execution_mode != ExecutionMode.DIRECT_WORKER:
            raise ValueError(f"task {task_id} is not a direct-worker task")
        require_task_transition(task.state, TaskLifecycleState.RUNNING)
        if (
            task.state == TaskLifecycleState.RUNNING
            and task.worker_session_id is not None
            and not allow_restart
        ):
            raise InvalidTransitionError(f"task {task_id} already has a running worker")
        if self._budget_guard is not None:
            exceeded = self._budget_guard(task)
            if exceeded is not None:
                spent_micros, limit_micros = exceeded
                title, message = format_budget_exhausted_message(spent_micros, limit_micros)
                self._state_machine.record_systemic_blocker(
                    task.owner_user_id,
                    SystemNoticeKind.BUDGET_EXHAUSTED,
                    f"budget:agent:{task.agent_id}",
                    title,
                    message,
                    [task.id],
                    agent_id=task.agent_id,
                    target_state=TaskLifecycleState.PAUSED_BUDGET,
                )
                paused = self._store.get_task(task.id) or task
                card = ProgressCardPayload(
                    task_id=paused.id,
                    state=paused.state,
                    change_summary=title,
                    card_hash=paused.last_card_hash or "",
                    emitted_at=paused.updated_at,
                    requester_session_id=paused.requester_session_id,
                    result_summary=paused.result_summary,
                )
                if self._card_sink is not None:
                    self._card_sink(paused, card)
                return paused, card
        launched: WorkerLaunchResult | None = None
        requester_session_id: str | None = None
        if worker_session_id is None:
            if self._worker_launcher is None:
                raise ValueError("a worker_session_id or a worker launcher is required")
            launched = self._worker_launcher(task)
            if require_turn_delivery and not launched.turn_delivered:
                raise RuntimeError(f"No live host is bound to run task {task.id} automatically")
            worker_session_id = launched.worker_session_id
            host_id = launched.host_id
            requester_session_id = launched.requester_session_id
        updated, card = self._state_machine.transition_task(
            task.id,
            TaskLifecycleState.RUNNING,
            change_summary=f"Started: {task.title}",
            requester_session_id=requester_session_id,
            worker_session_id=worker_session_id,
            host_id=host_id,
            count_stall_restart=count_stall_restart,
        )
        # Deliver the initial turn only after worker_session_id is committed so a fast
        # SessionTurnEnd can never race ahead of the store row.
        if launched is not None and launched.start_turn is not None:
            delivered = launched.start_turn()
            if delivered is False:
                raise RuntimeError(
                    f"Turn delivery was refused for worker session {worker_session_id}"
                )
        self._emit(updated, card)
        return updated, card

    def complete_worker(
        self,
        worker_session_id: str,
        *,
        result_summary: str | None = None,
        succeeded: bool = True,
    ) -> tuple[TaskLifecycle, ProgressCardPayload | None] | None:
        """Write a worker's result onto its task in one transaction.

        The task ends ``done`` on success, else ``stuck``. Returns None when no live
        task belongs to *worker_session_id* or the result changed nothing, so a
        repeated or late report is a no-op.
        """
        task = self._store.get_task_by_worker_session(worker_session_id)
        if task is None or task.state in TERMINAL_TASK_STATES:
            return None
        verb = "Finished" if succeeded else "Could not finish"
        updated, card = self._state_machine.complete_worker_task(
            task.id,
            succeeded=succeeded,
            change_summary=f"{verb}: {task.title}",
            result_summary=result_summary,
            worker_session_id=worker_session_id,
        )
        if updated == task:
            return None
        self._emit(updated, card)
        return updated, card

    def _emit(self, task: TaskLifecycle, card: ProgressCardPayload | None) -> None:
        if card is not None and self._card_sink is not None:
            self._card_sink(task, card)
