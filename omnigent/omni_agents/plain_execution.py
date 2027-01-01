"""Plain-task execution: one ephemeral worker runs a task and reports straight back.

A plain task needs no planner, coordinator, or hand-off chain. The dispatcher starts
a single worker session, marks the task running, and when the worker finishes it
writes the result onto the task in one transition, so the requester sees one
progress card per visible change and nothing else.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from omnigent.omni_agents.lifecycle_graph import InvalidTransitionError, require_task_transition
from omnigent.omni_agents.models import (
    TERMINAL_TASK_STATES,
    ExecutionMode,
    ProgressCardPayload,
    TaskLifecycle,
    TaskLifecycleState,
)
from omnigent.omni_agents.state_machine import TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore

__all__ = [
    "PlainTaskDispatcher",
    "ProgressCardSink",
    "WorkerLaunchResult",
    "WorkerLauncher",
]


@dataclass(frozen=True)
class WorkerLaunchResult:
    """The worker session a launcher started for a task, and the host serving it."""

    worker_session_id: str
    host_id: str | None = None


class WorkerLauncher(Protocol):
    """Starts one ephemeral worker session for *task*."""

    def __call__(self, task: TaskLifecycle) -> WorkerLaunchResult: ...


class ProgressCardSink(Protocol):
    """Posts a progress card for *task* to its requester."""

    def __call__(self, task: TaskLifecycle, card: ProgressCardPayload) -> None: ...


class PlainTaskDispatcher:
    """Runs plain tasks on one direct worker each, through the state machine."""

    def __init__(
        self,
        state_machine: TaskStateMachine,
        *,
        store: SqlAlchemyOmniOrchestrationStore | None = None,
        worker_launcher: WorkerLauncher | None = None,
        card_sink: ProgressCardSink | None = None,
    ) -> None:
        self._state_machine = state_machine
        # The state machine's store is the one every transition commits to.
        self._store = store if store is not None else state_machine.store
        self._worker_launcher = worker_launcher
        self._card_sink = card_sink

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
        if worker_session_id is None:
            if self._worker_launcher is None:
                raise ValueError("a worker_session_id or a worker launcher is required")
            launched = self._worker_launcher(task)
            worker_session_id, host_id = launched.worker_session_id, launched.host_id
        updated, card = self._state_machine.transition_task(
            task.id,
            TaskLifecycleState.RUNNING,
            change_summary=f"Started: {task.title}",
            worker_session_id=worker_session_id,
            host_id=host_id,
            count_stall_restart=count_stall_restart,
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
