"""Indexed, bounded persistence for the typed orchestration records.

Every list reads one index per query shape and pages by keyset. Sets the code
caps on write (a blocker group's paused tasks, a task's steps, hand-offs and open
items) are read with ``LIMIT cap + 1`` and fail on truncation. Methods take an
optional ``session`` so the state machine can compose writes in one transaction.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from itertools import batched

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from omnigent.db import omni_agents_models as codes
from omnigent.db.db_models import current_workspace_id
from omnigent.db.omni_agents_models import SqlOmniHandoff, SqlOmniTaskLifecycle
from omnigent.db.utils import now_epoch
from omnigent.omni_agents.feed_store import (
    MAX_OPEN_ITEMS_PER_TASK,
    MAX_TASKS_PER_BLOCKER_GROUP,
    NoticeFeedStore,
)
from omnigent.omni_agents.models import (
    HandoffRecord,
    HandoffState,
    TaskLifecycle,
    TaskLifecycleState,
    TaskPage,
    TaskPriority,
)
from omnigent.omni_agents.records import (
    HANDOFF_CODECS,
    HANDOFF_STATE,
    MAX_PAGE_SIZE,
    TASK_CODECS,
    TASK_PRIORITY,
    TASK_STATE,
    CapacityExceededError,
    apply_columns,
    capped,
    normalized_tokens,
    scan_newest_first,
    to_columns,
    to_record,
)

__all__ = [
    "MAX_CHILD_TASKS",
    "MAX_HANDOFFS_PER_TASK",
    "MAX_OPEN_ITEMS_PER_TASK",
    "MAX_TASKS_PER_BLOCKER_GROUP",
    "SqlAlchemyOmniOrchestrationStore",
]

# Most steps one task may have, and most hand-offs per task.
MAX_CHILD_TASKS = 500
MAX_HANDOFFS_PER_TASK = 100
_IN_CHUNK = 500
_ALL_STATE_CODES = sorted(codes.TASK_STATE_CODES.values())
_EMPTY_WORKSPACE_TTL_SECONDS = 5.0


class SqlAlchemyOmniOrchestrationStore(NoticeFeedStore):
    """Reads and writes the ``omni_*`` orchestration tables for the current workspace."""

    def __init__(self, engine: Engine, *, clock: Callable[[], int] = now_epoch) -> None:
        super().__init__(engine, clock=clock)
        self._empty_checked_at: dict[int, float] = {}

    def _is_known_empty(self) -> bool:
        checked = self._empty_checked_at.get(current_workspace_id())
        return checked is not None and (time.monotonic() - checked) < _EMPTY_WORKSPACE_TTL_SECONDS

    def _maybe_mark_empty(self, session: Session) -> None:
        workspace_id = current_workspace_id()
        has_any = session.scalars(
            select(SqlOmniTaskLifecycle.id)
            .where(SqlOmniTaskLifecycle.workspace_id == workspace_id)
            .limit(1)
        ).first()
        if has_any is None:
            self._empty_checked_at[workspace_id] = time.monotonic()

    # ── Tasks ──────────────────────────────────────────

    def insert_task(self, session: Session, task: TaskLifecycle) -> None:
        self._empty_checked_at.pop(current_workspace_id(), None)
        session.add(SqlOmniTaskLifecycle(**to_columns(task, TASK_CODECS)))

    def update_task(self, session: Session, task: TaskLifecycle) -> None:
        row = session.get(SqlOmniTaskLifecycle, (current_workspace_id(), task.id))
        if row is None:
            raise KeyError(task.id)
        apply_columns(row, to_columns(task, TASK_CODECS))

    def get_task(
        self, task_id: str, *, session: Session | None = None, for_update: bool = False
    ) -> TaskLifecycle | None:
        model = SqlOmniTaskLifecycle
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(), model.id == task_id
        )
        with self._scope(session, "get_task", write=False) as active:
            row = active.scalars(stmt.with_for_update() if for_update else stmt).first()
            return None if row is None else to_record(TaskLifecycle, row, TASK_CODECS)

    def get_tasks(
        self,
        session: Session | None,
        task_ids: Iterable[str],
        *,
        for_update: bool | None = None,
    ) -> list[TaskLifecycle]:
        """Read tasks by id in key order and chunks of the ``IN`` cap.

        When *session* is provided, rows are locked with ``FOR UPDATE`` by default
        (matching transactional callers). When *session* is ``None``, opens a
        read-only session without locking.
        """
        ids = sorted(set(task_ids))
        if not ids:
            return []
        lock_rows = (session is not None) if for_update is None else for_update
        model = SqlOmniTaskLifecycle
        tasks: list[TaskLifecycle] = []
        with self._scope(session, "get_tasks", write=lock_rows) as active:
            for chunk in batched(ids, _IN_CHUNK):
                stmt = select(model).where(
                    model.workspace_id == current_workspace_id(), model.id.in_(chunk)
                )
                ordered = stmt.order_by(model.id)
                rows = active.scalars(ordered.with_for_update() if lock_rows else ordered)
                tasks.extend(to_record(TaskLifecycle, row, TASK_CODECS) for row in rows)
        return tasks

    def get_task_by_worker_session(
        self,
        worker_session_id: str,
        *,
        owner_user_id: str | None = None,
        session: Session | None = None,
    ) -> TaskLifecycle | None:
        """The task *worker_session_id* runs, or None; *owner_user_id* narrows it to one owner."""
        if session is None and self._is_known_empty():
            return None
        model = SqlOmniTaskLifecycle
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(),
            model.worker_session_id == worker_session_id,
        )
        with self._scope(session, "get_task_by_worker_session", write=False) as active:
            rows = active.scalars(stmt.order_by(model.id).limit(MAX_PAGE_SIZE))
            # The worker index has no owner column, so the owner check runs on its few rows.
            row = next(
                (r for r in rows if owner_user_id is None or r.owner_user_id == owner_user_id),
                None,
            )
            if row is None and session is None:
                self._maybe_mark_empty(active)
            return None if row is None else to_record(TaskLifecycle, row, TASK_CODECS)

    def list_tasks(
        self,
        *,
        owner_user_id: str,
        agent_id: str | None = None,
        goal_id: str | None = None,
        states: Iterable[TaskLifecycleState] | None = None,
        priority: TaskPriority | None = None,
        query: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> TaskPage:
        """An owner's tasks, most recently updated first, read on the narrowest index.

        A goal or agent filter reads that index one state at a time and merges the
        pages; otherwise the owner's index serves the read. Priority and the text
        query filter each page in Python, since titles are opaque envelopes.
        """
        model = SqlOmniTaskLifecycle
        state_codes = sorted({TASK_STATE.encode(state) for state in states}) if states else None
        if goal_id is not None:
            filters, wanted = [model.goal_id == goal_id], state_codes or _ALL_STATE_CODES
        elif agent_id is not None:
            filters, wanted = [model.agent_id == agent_id], state_codes or _ALL_STATE_CODES
        else:
            filters, wanted = [model.owner_user_id == owner_user_id], state_codes
        partitions = [model.state == code for code in wanted] if wanted else [None]
        priority_code = TASK_PRIORITY.encode_opt(priority)
        query_tokens = normalized_tokens(query) if query else set()

        def keep(row: SqlOmniTaskLifecycle) -> bool:
            return (
                row.owner_user_id == owner_user_id
                and (agent_id is None or row.agent_id == agent_id)
                and (priority_code is None or row.priority == priority_code)
                and query_tokens <= normalized_tokens(f"{row.title} {row.change_summary}")
            )

        with self._read("list_tasks") as session:
            rows, next_cursor = scan_newest_first(
                session, model, model.updated_at, filters, partitions, keep, limit, cursor
            )
            tasks = [to_record(TaskLifecycle, row, TASK_CODECS) for row in rows]
        return TaskPage(tasks=tasks, next_cursor=next_cursor)

    def list_tasks_by_blocker_group(
        self,
        group_key: str,
        *,
        owner_user_id: str | None = None,
        session: Session | None = None,
    ) -> list[TaskLifecycle]:
        """The tasks one blocker paused; with *owner_user_id*, only that owner's, in SQL.

        The cap applies per owner, so one owner's paused tasks never fail another's read.
        """
        if session is None and self._is_known_empty():
            return []
        model = SqlOmniTaskLifecycle
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(), model.blocker_group_key == group_key
        )
        if owner_user_id is not None:
            stmt = stmt.where(model.owner_user_id == owner_user_id)
        with self._scope(session, "list_tasks_by_blocker_group", write=False) as active:
            rows = capped(
                active,
                stmt.order_by(model.state, model.id),
                MAX_TASKS_PER_BLOCKER_GROUP,
                "tasks paused by one blocker",
            )
            if not rows and session is None:
                self._maybe_mark_empty(active)
            return [to_record(TaskLifecycle, row, TASK_CODECS) for row in rows]

    def list_stale_running_tasks(
        self, cutoff_epoch: int, *, limit: int = 100
    ) -> list[TaskLifecycle]:
        """Running tasks whose last progress is older than *cutoff_epoch*, oldest first."""
        model = SqlOmniTaskLifecycle
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(),
            model.state == TASK_STATE.encode(TaskLifecycleState.RUNNING),
            model.last_progress_at < cutoff_epoch,
        )
        with self._read("list_stale_running_tasks") as session:
            page = stmt.order_by(model.last_progress_at, model.id).limit(min(limit, MAX_PAGE_SIZE))
            return [to_record(TaskLifecycle, row, TASK_CODECS) for row in session.scalars(page)]

    def list_child_tasks(
        self, parent_task_id: str, *, session: Session | None = None
    ) -> list[TaskLifecycle]:
        model = SqlOmniTaskLifecycle
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(), model.parent_task_id == parent_task_id
        )
        with self._scope(session, "list_child_tasks", write=False) as active:
            rows = capped(active, stmt.order_by(model.id), MAX_CHILD_TASKS, "child tasks")
            return [to_record(TaskLifecycle, row, TASK_CODECS) for row in rows]

    # ── Hand-offs ──────────────────────────────────────

    def create_handoff(self, record: HandoffRecord, *, session: Session | None = None) -> None:
        with self._scope(session, "create_handoff", write=True) as active:
            existing = self.list_handoffs_for_task(record.source_task_id, session=active)
            if len(existing) >= MAX_HANDOFFS_PER_TASK:
                raise CapacityExceededError(f"more than {MAX_HANDOFFS_PER_TASK} hand-offs")
            active.add(SqlOmniHandoff(**to_columns(record, HANDOFF_CODECS)))

    def get_handoff(
        self, handoff_id: str, *, session: Session | None = None, for_update: bool = False
    ) -> HandoffRecord | None:
        model = SqlOmniHandoff
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(), model.id == handoff_id
        )
        with self._scope(session, "get_handoff", write=False) as active:
            row = active.scalars(stmt.with_for_update() if for_update else stmt).first()
            return None if row is None else to_record(HandoffRecord, row, HANDOFF_CODECS)

    def list_handoffs_for_task(
        self,
        source_task_id: str,
        *,
        states: Iterable[HandoffState] | None = None,
        session: Session | None = None,
    ) -> list[HandoffRecord]:
        model = SqlOmniHandoff
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(), model.source_task_id == source_task_id
        )
        if states is not None:
            stmt = stmt.where(model.state.in_(sorted(HANDOFF_STATE.encode(s) for s in states)))
        with self._scope(session, "list_handoffs_for_task", write=False) as active:
            rows = capped(
                active, stmt.order_by(model.state, model.id), MAX_HANDOFFS_PER_TASK, "hand-offs"
            )
            return [to_record(HandoffRecord, row, HANDOFF_CODECS) for row in rows]

    def list_handoffs_for_agent(
        self, target_agent_id: str, state: HandoffState, *, limit: int = 100
    ) -> list[HandoffRecord]:
        """The hand-offs waiting on one agent in one state, in id order."""
        model = SqlOmniHandoff
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(),
            model.target_agent_id == target_agent_id,
            model.state == HANDOFF_STATE.encode(state),
        )
        with self._read("list_handoffs_for_agent") as session:
            rows = session.scalars(stmt.order_by(model.id).limit(min(limit, MAX_PAGE_SIZE)))
            return [to_record(HandoffRecord, row, HANDOFF_CODECS) for row in rows]

    def update_handoff(self, record: HandoffRecord, *, session: Session | None = None) -> None:
        with self._scope(session, "update_handoff", write=True) as active:
            row = active.get(SqlOmniHandoff, (current_workspace_id(), record.id))
            if row is None:
                raise KeyError(record.id)
            apply_columns(row, to_columns(record, HANDOFF_CODECS))
