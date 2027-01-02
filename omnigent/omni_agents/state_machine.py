"""The single authoritative writer of task and hand-off lifecycle state.

Every state change validates against a typed transition graph and commits in one
transaction with its side effects: ending a task clears its open "Needs you"
items and cancels its open hand-offs, a finished hand-off reports back to its
source task, and a systemic blocker pauses its tasks behind one grouped notice
and one grouped item. Progress cards are emitted only when what a requester sees
changes, decided by a digest of the card's content.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from sqlalchemy.orm import Session

from omnigent.db.omni_agents_models import OMNI_GROUP_KEY_MAX_CHARS
from omnigent.omni_agents.lifecycle_graph import (
    BLOCKED_TASK_STATES,
    InvalidTransitionError,
    check_subtask_step,
    is_valid_handoff_transition,
    is_valid_task_transition,
    progress_card_hash,
    require_task_transition,
)
from omnigent.omni_agents.models import (
    OPEN_HANDOFF_STATES,
    TERMINAL_HANDOFF_STATES,
    TERMINAL_TASK_STATES,
    BulkUnblockResult,
    ExecutionMode,
    HandoffRecord,
    HandoffState,
    NeedsYouItem,
    NeedsYouItemKind,
    NeedsYouStatus,
    NoticeActionKind,
    ProgressCardPayload,
    SubtaskStep,
    SystemicBanner,
    SystemNotice,
    SystemNoticeKind,
    SystemNoticeSeverity,
    SystemNoticeStatus,
    TaskFormFactor,
    TaskLifecycle,
    TaskLifecycleState,
    TaskPriority,
    TaskSourceKind,
    banner_action_link,
)
from omnigent.omni_agents.records import CapacityExceededError
from omnigent.omni_agents.store import (
    MAX_CHILD_TASKS,
    MAX_TASKS_PER_BLOCKER_GROUP,
    SqlAlchemyOmniOrchestrationStore,
)
from omnigent.util.uuid import nonsecret_uuid4_hex


class TaskStateMachine:
    """Validates and commits every task and hand-off state change."""

    def __init__(self, store: SqlAlchemyOmniOrchestrationStore) -> None:
        self._store = store

    @property
    def store(self) -> SqlAlchemyOmniOrchestrationStore:
        """The underlying orchestration store."""
        return self._store

    def _locked_task(self, session: Session, task_id: str) -> TaskLifecycle:
        task = self._store.get_task(task_id, session=session, for_update=True)
        if task is None:
            raise KeyError(task_id)
        return task

    def create_task(
        self,
        *,
        owner_user_id: str,
        agent_id: str,
        project_id: str,
        title: str,
        description: str | None = None,
        change_summary: str = "",
        parent_task_id: str | None = None,
        step: SubtaskStep | None = None,
        goal_id: str | None = None,
        ticket_id: str | None = None,
        priority: TaskPriority = TaskPriority.NORMAL,
        form_factor: TaskFormFactor = TaskFormFactor.TASK,
        execution_mode: ExecutionMode = ExecutionMode.DIRECT_WORKER,
        source_kind: TaskSourceKind | None = None,
        source_url: str | None = None,
        requester_session_id: str | None = None,
    ) -> TaskLifecycle:
        """Queue a new task; a child sub-task's *step* must make it a distinct step."""
        if not title.strip():
            raise ValueError("Task title must not be empty")
        if step is not None and parent_task_id is None:
            raise ValueError("Step metadata applies only to a sub-task with a parent_task_id")

        def write(session: Session) -> TaskLifecycle:
            if parent_task_id is not None:
                parent = self._locked_task(session, parent_task_id)
                siblings = self._store.list_child_tasks(parent_task_id, session=session)
                if len(siblings) >= MAX_CHILD_TASKS:
                    raise CapacityExceededError(f"more than {MAX_CHILD_TASKS} child tasks")
                # The parent's row lock serializes its steps, which keeps step keys unique;
                # the enveloped column cannot carry a unique index.
                check_subtask_step(step, parent=parent, child_agent_id=agent_id, siblings=siblings)
            now = self._store.now()
            task = TaskLifecycle(
                id=nonsecret_uuid4_hex(),
                agent_id=agent_id,
                project_id=project_id,
                owner_user_id=owner_user_id,
                state=TaskLifecycleState.QUEUED,
                title=title,
                description=description.strip() or None if description is not None else None,
                change_summary=change_summary,
                last_progress_at=now,
                created_at=now,
                updated_at=now,
                priority=priority,
                form_factor=form_factor,
                execution_mode=execution_mode,
                ticket_id=ticket_id,
                parent_task_id=parent_task_id,
                step_key=step.step_key if step is not None else None,
                goal_id=goal_id,
                source_kind=source_kind,
                source_url=source_url,
                requester_session_id=requester_session_id,
            )
            self._store.insert_task(session, task)
            return task

        return self._store.run_write("create_task", write)

    def transition_task(
        self,
        task_id: str,
        new_state: TaskLifecycleState,
        *,
        change_summary: str,
        result_summary: str | None = None,
        requester_session_id: str | None = None,
        worker_session_id: str | None = None,
        host_id: str | None = None,
        blocker_group_key: str | None = None,
        count_stall_restart: bool = False,
    ) -> tuple[TaskLifecycle, ProgressCardPayload | None]:
        """Move a task and return it with the progress card to post, if the card changed.

        :param count_stall_restart: Record this move as the task's automatic restart.
        """

        def write(session: Session) -> tuple[TaskLifecycle, ProgressCardPayload | None]:
            task = self._locked_task(session, task_id)
            if count_stall_restart:
                task = replace(task, stall_restart_count=task.stall_restart_count + 1)
            return self._apply(
                session,
                task,
                new_state,
                change_summary=change_summary,
                result_summary=result_summary,
                requester_session_id=requester_session_id,
                worker_session_id=worker_session_id,
                host_id=host_id,
                blocker_group_key=blocker_group_key,
            )

        return self._store.run_write("transition_task", write)

    def set_task_goal(self, task_id: str, goal_id: str | None) -> TaskLifecycle:
        """Link or unlink *task_id* to *goal_id* without changing lifecycle state."""

        def write(session: Session) -> TaskLifecycle:
            task = self._locked_task(session, task_id)
            updated = replace(task, goal_id=goal_id, updated_at=self._store.now())
            self._store.update_task(session, updated)
            return updated

        return self._store.run_write("set_task_goal", write)

    def complete_worker_task(
        self,
        task_id: str,
        *,
        succeeded: bool,
        change_summary: str,
        result_summary: str | None = None,
        worker_session_id: str | None = None,
    ) -> tuple[TaskLifecycle, ProgressCardPayload | None]:
        """Write a worker's result in one transaction: ``done`` on success, else ``stuck``.

        A task waiting on a person or a dependency passes through running first. A task
        that already ended, moved to another worker, or cannot take the result is
        returned unchanged with no card, so a repeated turn end is a no-op.
        """
        target = TaskLifecycleState.DONE if succeeded else TaskLifecycleState.STUCK

        def write(session: Session) -> tuple[TaskLifecycle, ProgressCardPayload | None]:
            task = self._locked_task(session, task_id)
            if task.state in TERMINAL_TASK_STATES or (
                worker_session_id is not None and task.worker_session_id != worker_session_id
            ):
                return task, None
            if not is_valid_task_transition(task.state, target):
                if not is_valid_task_transition(task.state, TaskLifecycleState.RUNNING):
                    return task, None
                task, _ = self._apply(
                    session, task, TaskLifecycleState.RUNNING, change_summary=task.change_summary
                )
            return self._apply(
                session,
                task,
                target,
                change_summary=change_summary,
                result_summary=result_summary,
            )

        return self._store.run_write("complete_worker_task", write)

    def _apply(
        self,
        session: Session,
        task: TaskLifecycle,
        new_state: TaskLifecycleState,
        *,
        change_summary: str,
        result_summary: str | None = None,
        requester_session_id: str | None = None,
        worker_session_id: str | None = None,
        host_id: str | None = None,
        blocker_group_key: str | None = None,
    ) -> tuple[TaskLifecycle, ProgressCardPayload | None]:
        require_task_transition(task.state, new_state)
        now = self._store.now()
        blocker = blocker_group_key or task.blocker_group_key
        updated = replace(
            task,
            state=new_state,
            change_summary=change_summary,
            result_summary=result_summary if result_summary is not None else task.result_summary,
            requester_session_id=task.requester_session_id or requester_session_id,
            worker_session_id=worker_session_id or task.worker_session_id,
            host_id=host_id or task.host_id,
            blocker_group_key=blocker if new_state in BLOCKED_TASK_STATES else None,
            last_progress_at=now,
            updated_at=now,
        )
        card_hash = progress_card_hash(new_state, change_summary, updated.result_summary)
        card = None
        if card_hash != task.last_card_hash:
            updated = replace(updated, last_card_hash=card_hash)
            card = ProgressCardPayload(
                task_id=task.id,
                state=new_state,
                change_summary=change_summary,
                card_hash=card_hash,
                emitted_at=now,
                requester_session_id=updated.requester_session_id,
                result_summary=updated.result_summary,
            )
        self._store.update_task(session, updated)
        if new_state in TERMINAL_TASK_STATES:
            self._store.clear_needs_you_for_task(task.id, session=session)
            open_handoffs = self._store.list_handoffs_for_task(
                task.id, states=OPEN_HANDOFF_STATES, session=session
            )
            for handoff in open_handoffs:
                canceled = replace(handoff, state=HandoffState.CANCELED, updated_at=now)
                self._store.update_handoff(canceled, session=session)
        return updated, card

    def record_systemic_blocker(
        self,
        owner_user_id: str,
        notice_kind: SystemNoticeKind,
        group_key: str,
        title: str,
        message: str,
        affected_task_ids: Iterable[str],
        *,
        agent_id: str | None = None,
        action_kind: NoticeActionKind | None = NoticeActionKind.BULK_UNBLOCK,
        target_state: TaskLifecycleState = TaskLifecycleState.PAUSED_BUDGET,
        severity: SystemNoticeSeverity = SystemNoticeSeverity.WARNING,
    ) -> SystemicBanner:
        """Pause every affected task behind one grouped notice and one grouped item."""
        if not group_key or len(group_key) > OMNI_GROUP_KEY_MAX_CHARS:
            raise ValueError(f"group_key must be 1 to {OMNI_GROUP_KEY_MAX_CHARS} characters")
        if target_state not in BLOCKED_TASK_STATES:
            raise ValueError(f"a systemic blocker cannot hold tasks in {target_state}")
        requested = set(affected_task_ids)

        def write(session: Session) -> SystemicBanner:
            tasks = self._store.get_tasks(session, requested)
            missing = requested - {task.id for task in tasks}
            if missing or any(task.owner_user_id != owner_user_id for task in tasks):
                raise KeyError("an affected task does not exist for this owner")
            already = {
                task.id
                for task in self._store.list_tasks_by_blocker_group(
                    group_key, owner_user_id=owner_user_id, session=session
                )
            }
            live = [task for task in tasks if task.state not in TERMINAL_TASK_STATES]
            affected = sorted(already | {task.id for task in live})
            if len(affected) > MAX_TASKS_PER_BLOCKER_GROUP:
                raise CapacityExceededError("too many tasks for one systemic blocker")
            now = self._store.now()
            for task in live:
                require_task_transition(task.state, target_state)
                paused = replace(
                    task,
                    state=target_state,
                    blocker_group_key=group_key,
                    change_summary=title,
                    last_progress_at=now,
                    updated_at=now,
                    last_card_hash=progress_card_hash(target_state, title, task.result_summary),
                )
                self._store.update_task(session, paused)
            notice = self._store.upsert_system_notice(
                SystemNotice(
                    id=nonsecret_uuid4_hex(),
                    owner_user_id=owner_user_id,
                    notice_kind=notice_kind,
                    group_key=group_key,
                    severity=severity,
                    status=SystemNoticeStatus.ACTIVE,
                    title=title,
                    message=message,
                    created_at=now,
                    updated_at=now,
                    agent_id=agent_id,
                    action_kind=action_kind,
                    metadata={"affected_count": len(affected)},
                ),
                session=session,
            )
            item = self._store.create_or_update_needs_you_item(
                NeedsYouItem(
                    id=nonsecret_uuid4_hex(),
                    owner_user_id=owner_user_id,
                    item_kind=NeedsYouItemKind.SYSTEMIC_BLOCKER,
                    status=NeedsYouStatus.OPEN,
                    title=title,
                    body=message,
                    created_at=now,
                    updated_at=now,
                    agent_id=agent_id,
                    group_key=group_key,
                    options={
                        "notice_id": notice.id,
                        "notice_kind": str(notice_kind),
                        "action_kind": str(action_kind) if action_kind else None,
                    },
                ),
                session=session,
            )
            action_label, action_url = banner_action_link(action_kind)
            return SystemicBanner(
                group_key=group_key,
                title=title,
                message=message,
                affected_task_ids=affected,
                affected_count=len(affected),
                item_ids=[item.id],
                action_kind=action_kind,
                notice_kind=notice_kind,
                action_label=action_label,
                action_url=action_url,
            )

        return self._store.run_write("record_systemic_blocker", write)

    def bulk_unblock(
        self,
        owner_user_id: str,
        group_key: str,
        *,
        change_summary: str | None = None,
    ) -> BulkUnblockResult:
        """Resolve one blocker's notice and item and requeue every task it paused, at once."""
        summary = (
            change_summary if change_summary is not None else "Resumed — re-queued for execution"
        )

        def write(session: Session) -> BulkUnblockResult:
            notice_ids = self._store.resolve_notices_by_group(
                owner_user_id, group_key, session=session
            )
            item_ids = self._store.clear_needs_you_by_group(
                owner_user_id, group_key, session=session
            )
            paused_ids = [
                task.id
                for task in self._store.list_tasks_by_blocker_group(
                    group_key, owner_user_id=owner_user_id, session=session
                )
            ]
            now = self._store.now()
            resumed: list[str] = []
            # Lock in key order, then re-check the group so tasks that moved meanwhile drop out.
            for task in self._store.get_tasks(session, paused_ids):
                if task.blocker_group_key != group_key:
                    continue
                if task.state in TERMINAL_TASK_STATES:
                    cleared = replace(task, blocker_group_key=None, updated_at=now)
                    self._store.update_task(session, cleared)
                    continue
                require_task_transition(task.state, TaskLifecycleState.QUEUED)
                requeued = replace(
                    task,
                    state=TaskLifecycleState.QUEUED,
                    blocker_group_key=None,
                    change_summary=summary,
                    updated_at=now,
                )
                self._store.update_task(session, requeued)
                resumed.append(task.id)
            return BulkUnblockResult(
                group_key=group_key,
                resumed_task_ids=resumed,
                resolved_notice_ids=notice_ids,
                cleared_item_ids=item_ids,
            )

        return self._store.run_write("bulk_unblock", write)

    def create_handoff(
        self,
        source_task_id: str,
        target_agent_id: str,
        *,
        target_ticket_id: str | None = None,
        change_summary: str = "Waiting on a hand-off",
    ) -> tuple[HandoffRecord, ProgressCardPayload | None]:
        """Dispatch a hand-off and park its source task until the target reports back."""

        def write(session: Session) -> tuple[HandoffRecord, ProgressCardPayload | None]:
            task = self._locked_task(session, source_task_id)
            if task.state in TERMINAL_TASK_STATES:
                raise InvalidTransitionError(f"a {task.state} task cannot hand off work")
            now = self._store.now()
            record = HandoffRecord(
                id=nonsecret_uuid4_hex(),
                source_task_id=task.id,
                source_agent_id=task.agent_id,
                target_agent_id=target_agent_id,
                state=HandoffState.DISPATCHED,
                dispatched_at=now,
                last_heartbeat_at=now,
                updated_at=now,
                target_ticket_id=target_ticket_id,
            )
            self._store.create_handoff(record, session=session)
            waiting = TaskLifecycleState.WAITING_ON_DEPENDENCY
            if task.state == waiting or not is_valid_task_transition(task.state, waiting):
                return record, None
            _, card = self._apply(session, task, waiting, change_summary=change_summary)
            return record, card

        return self._store.run_write("create_handoff", write)

    def transition_handoff(
        self, handoff_id: str, new_state: HandoffState, *, result_summary: str | None = None
    ) -> tuple[HandoffRecord, ProgressCardPayload | None]:
        """Move a hand-off; a finished one reports its result to its source task."""

        def write(session: Session) -> tuple[HandoffRecord, ProgressCardPayload | None]:
            handoff = self._store.get_handoff(handoff_id, session=session, for_update=True)
            if handoff is None:
                raise KeyError(handoff_id)
            if not is_valid_handoff_transition(handoff.state, new_state):
                raise InvalidTransitionError(
                    f"hand-off cannot move from {handoff.state} to {new_state}"
                )
            now = self._store.now()
            redispatch = new_state == HandoffState.DISPATCHED
            updated = replace(
                handoff,
                state=new_state,
                result_summary=result_summary or handoff.result_summary,
                retry_count=handoff.retry_count + (1 if redispatch else 0),
                dispatched_at=now if redispatch else handoff.dispatched_at,
                last_heartbeat_at=now,
                updated_at=now,
            )
            self._store.update_handoff(updated, session=session)
            if new_state not in TERMINAL_HANDOFF_STATES:
                return updated, None
            return updated, self._report_to_source(session, updated)

        return self._store.run_write("transition_handoff", write)

    def _report_to_source(
        self, session: Session, handoff: HandoffRecord
    ) -> ProgressCardPayload | None:
        task = self._locked_task(session, handoff.source_task_id)
        if task.state in TERMINAL_TASK_STATES:
            return None
        still_open = [
            other
            for other in self._store.list_handoffs_for_task(
                task.id, states=OPEN_HANDOFF_STATES, session=session
            )
            if other.id != handoff.id
        ]
        new_state = task.state
        if task.state == TaskLifecycleState.WAITING_ON_DEPENDENCY and not still_open:
            new_state = TaskLifecycleState.RUNNING
        outcome = {HandoffState.COMPLETED: "completed", HandoffState.CANCELED: "was canceled"}
        outcome_text = outcome.get(handoff.state, "failed")
        _, card = self._apply(
            session,
            task,
            new_state,
            change_summary=f"Hand-off to agent {handoff.target_agent_id} {outcome_text}",
            result_summary=handoff.result_summary,
        )
        return card
