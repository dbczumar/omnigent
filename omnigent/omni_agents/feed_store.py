"""System notices and the unified "Needs you" feed, grouped by systemic condition.

The base class owns the session makers the whole orchestration store shares.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Collection, Iterator, Sequence
from itertools import batched
from typing import Any, TypeVar

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from omnigent.db.db_models import current_workspace_id
from omnigent.db.omni_agents_models import (
    SqlOmniNeedsYouItem,
    SqlOmniSystemNotice,
    SqlOmniTaskLifecycle,
)
from omnigent.db.utils import make_named_managed_session_maker, now_epoch, run_write_transaction
from omnigent.omni_agents.models import (
    NeedsYouFeed,
    NeedsYouItem,
    NeedsYouItemKind,
    NeedsYouStatus,
    SystemNotice,
    SystemNoticeStatus,
)
from omnigent.omni_agents.records import (
    ITEM_CODECS,
    ITEM_STATUS,
    NOTICE_CODECS,
    NOTICE_STATUS,
    CapacityExceededError,
    apply_columns,
    build_banner,
    capped,
    scan_newest_first,
    to_columns,
    to_record,
)

_T = TypeVar("_T")

# Most tasks one systemic blocker may pause; record_systemic_blocker enforces it.
MAX_TASKS_PER_BLOCKER_GROUP = 1_000
# Most open items one task, session or group may hold.
MAX_OPEN_ITEMS_PER_TASK = 100
# Writers collapse a group into one active notice; concurrent first reports add a few.
_MAX_ACTIVE_NOTICES_PER_GROUP = 100
# Group keys per banner lookup, so one read stays within 10,001 rows.
_BANNER_KEY_CHUNK = 10


class NoticeFeedStore:
    """Notices and "Needs you" items for the current workspace, over shared session makers."""

    def __init__(self, engine: Engine, *, clock: Callable[[], int] = now_epoch) -> None:
        prefix = "omnigent.omni_agents"
        self._read = make_named_managed_session_maker(engine, query_name_prefix=prefix)
        self._write = make_named_managed_session_maker(
            engine, query_name_prefix=prefix, immediate=True
        )
        self._clock = clock

    def now(self) -> int:
        """Current epoch seconds from the store's clock."""
        return self._clock()

    def run_write(self, operation_name: str, callback: Callable[[Session], _T]) -> _T:
        """Run *callback* as one write transaction, replaying serialization failures."""
        return run_write_transaction(self._write, operation_name, callback)

    @contextlib.contextmanager
    def _scope(self, session: Session | None, name: str, *, write: bool) -> Iterator[Session]:
        if session is not None:
            yield session
            return
        with (self._write if write else self._read)(name) as opened:
            yield opened

    # ── System notices ─────────────────────────────────

    def _active_notices(self, session: Session, owner_user_id: str, group_key: str) -> list[Any]:
        model = SqlOmniSystemNotice
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(),
            model.owner_user_id == owner_user_id,
            model.group_key == group_key,
            model.status == NOTICE_STATUS.encode(SystemNoticeStatus.ACTIVE),
        )
        return capped(
            session,
            stmt.order_by(model.id).with_for_update(),
            _MAX_ACTIVE_NOTICES_PER_GROUP,
            "active notices in one group",
        )

    def upsert_system_notice(
        self, notice: SystemNotice, *, session: Session | None = None
    ) -> SystemNotice:
        """Write *notice*, or refresh its group's active notice in its place."""
        with self._scope(session, "upsert_system_notice", write=True) as active:
            existing = self._active_notices(active, notice.owner_user_id, notice.group_key)
            columns = to_columns(notice, NOTICE_CODECS)
            if existing:
                row = existing[0]
                apply_columns(row, columns)
            else:
                row = SqlOmniSystemNotice(**columns)
                active.add(row)
            active.flush()
            return to_record(SystemNotice, row, NOTICE_CODECS)

    def list_system_notices(
        self,
        owner_user_id: str,
        *,
        status: SystemNoticeStatus = SystemNoticeStatus.ACTIVE,
        agent_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[SystemNotice], str | None]:
        model = SqlOmniSystemNotice
        filters: list[Any] = [model.status == NOTICE_STATUS.encode(status)]
        if agent_id is not None:
            filters.append(model.agent_id == agent_id)
        with self._read("list_system_notices") as session:
            rows, next_cursor = scan_newest_first(
                session,
                model,
                model.updated_at,
                [model.owner_user_id == owner_user_id],
                filters,
                lambda _row: True,
                limit,
                cursor,
            )
            return [to_record(SystemNotice, row, NOTICE_CODECS) for row in rows], next_cursor

    def resolve_notices_by_group(
        self,
        owner_user_id: str,
        group_key: str,
        *,
        status: SystemNoticeStatus = SystemNoticeStatus.RESOLVED,
        session: Session | None = None,
    ) -> list[str]:
        with self._scope(session, "resolve_notices_by_group", write=True) as active:
            rows = self._active_notices(active, owner_user_id, group_key)
            now = self.now()
            for row in rows:
                row.status = NOTICE_STATUS.encode(status)
                row.resolved_at = row.updated_at = now
            return [row.id for row in rows]

    def dismiss_notice(self, notice_id: str) -> SystemNotice | None:
        with self._write("dismiss_notice") as session:
            row = session.get(SqlOmniSystemNotice, (current_workspace_id(), notice_id))
            if row is None:
                return None
            if row.status == NOTICE_STATUS.encode(SystemNoticeStatus.ACTIVE):
                row.status = NOTICE_STATUS.encode(SystemNoticeStatus.DISMISSED)
                row.resolved_at = row.updated_at = self.now()
            return to_record(SystemNotice, row, NOTICE_CODECS)

    # ── Needs you ──────────────────────────────────────

    def _open_items(self, session: Session, *filters: Any) -> list[Any]:
        model = SqlOmniNeedsYouItem
        stmt = select(model).where(
            model.workspace_id == current_workspace_id(),
            *filters,
            model.status == ITEM_STATUS.encode(NeedsYouStatus.OPEN),
        )
        return capped(
            session, stmt.order_by(model.id).with_for_update(), MAX_OPEN_ITEMS_PER_TASK, "items"
        )

    def create_or_update_needs_you_item(
        self, item: NeedsYouItem, *, session: Session | None = None
    ) -> NeedsYouItem:
        """Write *item*; a systemic item refreshes its group's open item instead."""
        model = SqlOmniNeedsYouItem
        columns = to_columns(item, ITEM_CODECS)
        with self._scope(session, "create_or_update_needs_you_item", write=True) as active:
            row = active.get(model, (current_workspace_id(), item.id))
            if (
                row is None
                and item.group_key
                and item.item_kind == NeedsYouItemKind.SYSTEMIC_BLOCKER
            ):
                grouped = self._open_items(
                    active,
                    model.owner_user_id == item.owner_user_id,
                    model.group_key == item.group_key,
                )
                row = next((r for r in grouped if r.item_kind == columns["item_kind"]), None)
            if row is not None:
                apply_columns(row, columns)
            else:
                if item.task_id is not None:
                    open_for_task = self._open_items(active, model.task_id == item.task_id)
                    if len(open_for_task) >= MAX_OPEN_ITEMS_PER_TASK:
                        raise CapacityExceededError("too many open items for one task")
                row = model(**columns)
                active.add(row)
            active.flush()
            return to_record(NeedsYouItem, row, ITEM_CODECS)

    def get_needs_you_item(self, item_id: str) -> NeedsYouItem | None:
        with self._read("get_needs_you_item") as session:
            row = session.get(SqlOmniNeedsYouItem, (current_workspace_id(), item_id))
            return None if row is None else to_record(NeedsYouItem, row, ITEM_CODECS)

    def list_open_needs_you_for_task(
        self, task_id: str, *, session: Session | None = None
    ) -> list[NeedsYouItem]:
        with self._scope(session, "list_open_needs_you_for_task", write=False) as active:
            rows = self._open_items(active, SqlOmniNeedsYouItem.task_id == task_id)
            return [to_record(NeedsYouItem, row, ITEM_CODECS) for row in rows]

    def list_open_needs_you_for_session(self, session_id: str) -> list[NeedsYouItem]:
        with self._read("list_open_needs_you_for_session") as session:
            rows = self._open_items(session, SqlOmniNeedsYouItem.session_id == session_id)
            return [to_record(NeedsYouItem, row, ITEM_CODECS) for row in rows]

    def list_needs_you_feed(
        self,
        owner_user_id: str,
        *,
        agent_id: str | None = None,
        task_id: str | None = None,
        requester_session_id: str | None = None,
        active_agent_ids: Collection[str] | None = None,
        status: NeedsYouStatus = NeedsYouStatus.OPEN,
        limit: int = 100,
        cursor: str | None = None,
    ) -> NeedsYouFeed:
        """An owner's items, newest first, with each group collapsed into one banner."""
        model = SqlOmniNeedsYouItem
        active_agents = set(active_agent_ids) if active_agent_ids is not None else None

        def keep(row: SqlOmniNeedsYouItem) -> bool:
            return (
                (agent_id is None or row.agent_id == agent_id)
                and (task_id is None or row.task_id == task_id)
                and (
                    requester_session_id is None
                    or row.requester_session_id == requester_session_id
                )
                and (
                    active_agents is None or row.agent_id is None or row.agent_id in active_agents
                )
            )

        with self._read("list_needs_you_feed") as session:
            rows, next_cursor = scan_newest_first(
                session,
                model,
                model.created_at,
                [model.owner_user_id == owner_user_id],
                [model.status == ITEM_STATUS.encode(status)],
                keep,
                limit,
                cursor,
            )
            items = [to_record(NeedsYouItem, row, ITEM_CODECS) for row in rows]
            grouped: dict[str, list[NeedsYouItem]] = {}
            for item in items:
                if item.group_key is not None:
                    grouped.setdefault(item.group_key, []).append(item)
            blocked = self._blocked_task_ids(
                session, owner_user_id, sorted(grouped), active_agents=active_agents
            )
        banners = [
            banner
            for key, group in grouped.items()
            if (banner := build_banner(key, group, blocked.get(key, set()))).affected_count > 0
        ]
        lone = [item for item in items if item.group_key is None]
        return NeedsYouFeed(items=lone, systemic_banners=banners, next_cursor=next_cursor)

    def _blocked_task_ids(
        self,
        session: Session,
        owner_user_id: str,
        group_keys: Sequence[str],
        *,
        active_agents: set[str] | None = None,
    ) -> dict[str, set[str]]:
        """The owner's paused tasks per blocker group, in one read per chunk of groups."""
        model = SqlOmniTaskLifecycle
        blocked: dict[str, set[str]] = {}
        for chunk in batched(group_keys, _BANNER_KEY_CHUNK):
            stmt = select(model.id, model.blocker_group_key, model.agent_id).where(
                model.workspace_id == current_workspace_id(),
                model.owner_user_id == owner_user_id,
                model.blocker_group_key.in_(chunk),
            )
            cap = MAX_TASKS_PER_BLOCKER_GROUP * len(chunk)
            rows = session.execute(stmt.limit(cap + 1)).all()
            if len(rows) > cap:
                raise CapacityExceededError("more paused tasks than the blocker groups allow")
            for row_id, group_key, row_agent_id in rows:
                if (
                    active_agents is not None
                    and row_agent_id is not None
                    and row_agent_id not in active_agents
                ):
                    continue
                blocked.setdefault(group_key, set()).add(row_id)
        return blocked

    def _clear_items(self, session: Session | None, *filters: Any) -> list[str]:
        with self._scope(session, "clear_needs_you", write=True) as active:
            rows = self._open_items(active, *filters)
            now = self.now()
            for row in rows:
                row.status = ITEM_STATUS.encode(NeedsYouStatus.CLEARED)
                row.resolved_at = row.updated_at = now
            return [row.id for row in rows]

    def clear_needs_you_for_task(
        self, task_id: str, *, session: Session | None = None
    ) -> list[str]:
        return self._clear_items(session, SqlOmniNeedsYouItem.task_id == task_id)

    def clear_needs_you_by_group(
        self, owner_user_id: str, group_key: str, *, session: Session | None = None
    ) -> list[str]:
        model = SqlOmniNeedsYouItem
        return self._clear_items(
            session, model.owner_user_id == owner_user_id, model.group_key == group_key
        )

    def answer_needs_you_item(self, item_id: str, answer: Any) -> NeedsYouItem | None:
        with self._write("answer_needs_you_item") as session:
            row = session.get(SqlOmniNeedsYouItem, (current_workspace_id(), item_id))
            if row is None:
                return None
            if row.status == ITEM_STATUS.encode(NeedsYouStatus.OPEN):
                row.answer_json = answer
                row.status = ITEM_STATUS.encode(NeedsYouStatus.ANSWERED)
                row.resolved_at = row.updated_at = self.now()
            return to_record(NeedsYouItem, row, ITEM_CODECS)
