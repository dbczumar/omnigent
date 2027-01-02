"""Persistence for sweep outcomes, live watches, category discoveries, and domain scopes.

Every read and write is scoped to ``current_workspace_id()``, as the other
workspace-scoped stores are. A record whose ``workspace_id`` is not the bound
workspace is refused rather than written under another tenant.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, TypeVar, cast
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import CursorResult, select, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from omnigent.db.db_models import current_workspace_id
from omnigent.db.utils import (
    SchemaPolicy,
    get_or_create_engine,
    make_named_managed_session_maker,
    now_epoch,
    run_write_transaction,
    schema_options,
)
from omnigent.omni_agents.proactive.models import (
    CategoryDiscoveryRecord,
    CategoryDiscoveryState,
    DomainScopeConfig,
    LiveWatchRecord,
    LiveWatchState,
    ProactiveSystemNotice,
    StoredSystemNotice,
    SweepOutcomeRecord,
    normalize_category_key,
)
from omnigent.omni_agents.proactive.tables import (
    ProactiveBase,
    SqlCategoryDiscovery,
    SqlDomainScope,
    SqlLiveWatch,
    SqlSweepOutcome,
    SqlSystemNotice,
)

_Model = TypeVar("_Model", bound=BaseModel)


def _affected(session: Session, stmt: Any) -> int:
    """Rows a write touched. ``Session.execute`` is typed as a generic result, not a cursor."""
    return cast(CursorResult[tuple[object]], session.execute(stmt)).rowcount


class _Unset:
    """Marks an update argument that was not passed, so ``None`` can still clear a field."""


_UNSET = _Unset()


def _row_values(record: BaseModel) -> dict[str, Any]:
    """Column values for *record*: enums become strings and tuples become JSON lists."""
    return record.model_dump(mode="json")


def _to_model(model: type[_Model], row: Any) -> _Model:
    return model.model_validate({c.key: getattr(row, c.key) for c in row.__table__.columns})


def _require_bound_workspace(workspace_id: int) -> None:
    if workspace_id != current_workspace_id():
        raise ValueError("record workspace_id must match the bound workspace")


def _in_workspace(model: Any, *clauses: Any) -> tuple[Any, ...]:
    return (model.workspace_id == current_workspace_id(), *clauses)


def _equal_filters(model: Any, **values: Any) -> list[Any]:
    """Equality filters for each value that is not None; None means no filter."""
    return [getattr(model, name) == v for name, v in values.items() if v is not None]


def _finalize_upsert(
    dialect: str,
    session: Session,
    stmt: Any,
    values: dict[str, Any],
    conflict: Sequence[str],
    update_columns: Sequence[str] | None,
) -> None:
    """Attach conflict handling to a dialect-specific insert statement and execute it."""
    stmt = stmt.values(**values)
    if dialect == "mysql":
        # MySQL has no DO NOTHING; a self-assignment on conflict changes nothing.
        cols = update_columns if update_columns is not None else [conflict[0]]
        stmt = stmt.on_duplicate_key_update(**{c: values[c] for c in cols})
    elif update_columns is None:
        stmt = stmt.on_conflict_do_nothing(index_elements=list(conflict))
    else:
        stmt = stmt.on_conflict_do_update(
            index_elements=list(conflict), set_={c: values[c] for c in update_columns}
        )
    session.execute(stmt)


class ProactiveStore:
    """Reads and writes proactive automation records for the bound workspace."""

    def __init__(self, storage_location: str, *, schema_policy: SchemaPolicy = "create") -> None:
        """Initialize the store.

        :param storage_location: SQLAlchemy database URI,
            e.g. ``"sqlite:///omnigent.db"``.
        :param schema_policy: ``"create"`` creates the proactive tables;
            ``"verify"`` expects them to exist already.
        """
        self._engine = get_or_create_engine(storage_location, **schema_options(schema_policy))
        if schema_policy == "create":
            ProactiveBase.metadata.create_all(self._engine)
        prefix = "omnigent.omni_agents.proactive"
        self._session = make_named_managed_session_maker(self._engine, query_name_prefix=prefix)
        self._session_immediate = make_named_managed_session_maker(
            self._engine, query_name_prefix=prefix, immediate=True
        )

    def _get(self, name: str, model: Any, record: type[_Model], *clauses: Any) -> _Model | None:
        with self._session(name) as session:
            row = session.scalars(
                select(model).where(*_in_workspace(model, *clauses))
            ).one_or_none()
            return _to_model(record, row) if row is not None else None

    def _list(
        self, name: str, model: Any, record: type[_Model], filters: list[Any], limit: int
    ) -> list[_Model]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        order = (
            model.created_at.desc() if hasattr(model, "created_at") else model.recorded_at.desc(),
            model.id.desc(),
        )
        stmt = select(model).where(*_in_workspace(model, *filters)).order_by(*order).limit(limit)
        with self._session(name) as session:
            return [_to_model(record, r) for r in session.scalars(stmt)]

    def _write(self, name: str, fn: Callable[[Session], Any]) -> Any:
        return run_write_transaction(self._session_immediate, name, fn)

    # Sweep outcomes

    def upsert_sweep_outcome(self, record: SweepOutcomeRecord) -> SweepOutcomeRecord:
        """Store *record*, or replace the outcome already stored for its ``run_id``.

        A retried run reports the same ``run_id``, so it replaces that run's
        outcome rather than adding a second one. The stored row keeps its id.
        """
        _require_bound_workspace(record.workspace_id)
        values = _row_values(record)
        keys = ("workspace_id", "run_id")

        def write(session: Session) -> SweepOutcomeRecord:
            cols = [k for k in values if k not in ("id", *keys)]
            dialect = self._engine.dialect.name
            if dialect == "mysql":
                stmt: Any = mysql_insert(SqlSweepOutcome)
            elif dialect == "sqlite":
                stmt = sqlite_insert(SqlSweepOutcome)
            else:
                stmt = pg_insert(SqlSweepOutcome)
            _finalize_upsert(dialect, session, stmt, values, keys, cols)
            row = session.scalars(_sweep_by_run(record.run_id)).one()
            return _to_model(SweepOutcomeRecord, row)

        return self._write("upsert_sweep_outcome", write)

    def get_sweep_outcome_by_run(self, run_id: str) -> SweepOutcomeRecord | None:
        """Return the outcome recorded for *run_id*, if any."""
        with self._session("get_sweep_outcome_by_run") as session:
            row = session.scalars(_sweep_by_run(run_id)).one_or_none()
            return _to_model(SweepOutcomeRecord, row) if row is not None else None

    def list_sweep_outcomes(
        self,
        *,
        agent_id: str | None = None,
        scheduled_task_id: str | None = None,
        goal_id: str | None = None,
        limit: int = 50,
    ) -> list[SweepOutcomeRecord]:
        """Return up to *limit* outcomes, newest first. A ``None`` filter matches all values."""
        filters = _equal_filters(
            SqlSweepOutcome,
            agent_id=agent_id,
            scheduled_task_id=scheduled_task_id,
            goal_id=goal_id,
        )
        return self._list(
            "list_sweep_outcomes", SqlSweepOutcome, SweepOutcomeRecord, filters, limit
        )

    # Live watches

    def create_live_watch(self, record: LiveWatchRecord) -> LiveWatchRecord:
        """Insert a new live watch."""
        _require_bound_workspace(record.workspace_id)
        row = SqlLiveWatch(**_row_values(record))

        def write(session: Session) -> None:
            session.add(row)

        self._write("create_live_watch", write)
        return record

    def get_live_watch(self, watch_id: str) -> LiveWatchRecord | None:
        """Return the watch with *watch_id*, if it exists in the bound workspace."""
        return self._get(
            "get_live_watch", SqlLiveWatch, LiveWatchRecord, SqlLiveWatch.id == watch_id
        )

    def list_live_watches(
        self,
        *,
        agent_id: str | None = None,
        goal_id: str | None = None,
        state: LiveWatchState | None = None,
        limit: int = 100,
    ) -> list[LiveWatchRecord]:
        """Return up to *limit* watches, newest first. A ``None`` filter matches all values."""
        filters = _equal_filters(
            SqlLiveWatch,
            agent_id=agent_id,
            goal_id=goal_id,
            state=None if state is None else LiveWatchState(state).value,
        )
        return self._list("list_live_watches", SqlLiveWatch, LiveWatchRecord, filters, limit)

    def record_live_watch_check(self, watch_id: str, checked_at: int) -> bool:
        """Count one check of an active watch. Returns False if the watch is not active."""
        stmt = (
            update(SqlLiveWatch)
            .where(*_active_watch(watch_id))
            .values(check_count=SqlLiveWatch.check_count + 1, last_checked_at=checked_at)
        )
        return self._write("record_live_watch_check", lambda s: _affected(s, stmt) == 1)

    def update_live_watch(
        self,
        watch_id: str,
        *,
        title: str | None = None,
        target_ref: str | None = None,
        check_interval_seconds: int | None = None,
    ) -> LiveWatchRecord | None:
        """Update editable fields on an active watch and return the updated record."""
        changes: dict[str, Any] = {}
        if title is not None:
            changes["title"] = title
        if target_ref is not None:
            changes["target_ref"] = target_ref
        if check_interval_seconds is not None:
            changes["check_interval_seconds"] = check_interval_seconds

        def write(session: Session) -> LiveWatchRecord | None:
            if changes:
                stmt = update(SqlLiveWatch).where(*_active_watch(watch_id)).values(**changes)
                if _affected(session, stmt) != 1:
                    return None
            row = session.scalars(
                select(SqlLiveWatch).where(*_active_watch(watch_id))
            ).one_or_none()
            return _to_model(LiveWatchRecord, row) if row is not None else None

        return self._write("update_live_watch", write)

    def transition_live_watch(
        self,
        watch_id: str,
        state: LiveWatchState,
        *,
        resolution_summary: str | None = None,
        resolved_at: int | None = None,
    ) -> bool:
        """Move an active watch to a terminal *state*, returning whether it moved.

        Idempotent: an unknown watch, or one that already left ``ACTIVE``, is left
        unchanged and returns False, so a repeated resolution cannot overwrite
        the first one.

        :raises ValueError: If *state* is ``ACTIVE``.
        """
        target = LiveWatchState(state)
        if target is LiveWatchState.ACTIVE:
            raise ValueError("a live watch can only move to a terminal state")
        stmt = (
            update(SqlLiveWatch)
            .where(*_active_watch(watch_id))
            .values(
                state=target.value,
                resolution_summary=resolution_summary,
                resolved_at=now_epoch() if resolved_at is None else resolved_at,
            )
        )
        return self._write("transition_live_watch", lambda s: _affected(s, stmt) == 1)

    # Category discoveries

    def create_category_discovery(
        self, record: CategoryDiscoveryRecord
    ) -> CategoryDiscoveryRecord:
        """Store a newly noticed category, or return the one already held for its key.

        A category is identified by ``(agent_id, category_key)``, so a
        rediscovery returns the existing record and never asks twice.
        """
        _require_bound_workspace(record.workspace_id)
        values = _row_values(record)
        keys = ("workspace_id", "agent_id", "category_key")

        def write(session: Session) -> CategoryDiscoveryRecord:
            dialect = self._engine.dialect.name
            if dialect == "mysql":
                stmt: Any = mysql_insert(SqlCategoryDiscovery)
            elif dialect == "sqlite":
                stmt = sqlite_insert(SqlCategoryDiscovery)
            else:
                stmt = pg_insert(SqlCategoryDiscovery)
            _finalize_upsert(dialect, session, stmt, values, keys, None)
            row = session.scalars(_discovery_by_key(record.agent_id, record.category_key)).one()
            return _to_model(CategoryDiscoveryRecord, row)

        return self._write("create_category_discovery", write)

    def get_category_discovery(self, discovery_id: str) -> CategoryDiscoveryRecord | None:
        """Return the discovery with *discovery_id*, if it exists in the bound workspace."""
        clause = SqlCategoryDiscovery.id == discovery_id
        return self._get(
            "get_category_discovery", SqlCategoryDiscovery, CategoryDiscoveryRecord, clause
        )

    def get_category_discovery_by_key(
        self, agent_id: str, category_key: str
    ) -> CategoryDiscoveryRecord | None:
        """Return the discovery for *category_key*, which is normalized before lookup."""
        key = normalize_category_key(category_key)
        with self._session("get_category_discovery_by_key") as session:
            row = session.scalars(_discovery_by_key(agent_id, key)).one_or_none()
            return _to_model(CategoryDiscoveryRecord, row) if row is not None else None

    def list_category_discoveries(
        self,
        *,
        agent_id: str | None = None,
        state: CategoryDiscoveryState | None = None,
        limit: int = 100,
    ) -> list[CategoryDiscoveryRecord]:
        """Return up to *limit* discoveries, newest first. A ``None`` filter matches all values."""
        filters = _equal_filters(
            SqlCategoryDiscovery,
            agent_id=agent_id,
            state=None if state is None else CategoryDiscoveryState(state).value,
        )
        return self._list(
            "list_category_discoveries",
            SqlCategoryDiscovery,
            CategoryDiscoveryRecord,
            filters,
            limit,
        )

    def update_category_discovery(
        self,
        discovery_id: str,
        *,
        state: CategoryDiscoveryState | _Unset = _UNSET,
        investigation_task_id: str | _Unset | None = _UNSET,
        investigation_summary: str | _Unset | None = _UNSET,
        adopted_goal_id: str | _Unset | None = _UNSET,
        asked_at: int | _Unset | None = _UNSET,
        decided_at: int | _Unset | None = _UNSET,
    ) -> CategoryDiscoveryRecord:
        """Update the fields passed in. Fields left out keep their stored values.

        :raises KeyError: If no discovery with *discovery_id* exists in the bound workspace.
        """
        passed = {
            "state": state,
            "investigation_task_id": investigation_task_id,
            "investigation_summary": investigation_summary,
            "adopted_goal_id": adopted_goal_id,
            "asked_at": asked_at,
            "decided_at": decided_at,
        }
        changes = {
            k: (CategoryDiscoveryState(v).value if k == "state" else v)
            for k, v in passed.items()
            if not isinstance(v, _Unset)
        }
        where = _in_workspace(SqlCategoryDiscovery, SqlCategoryDiscovery.id == discovery_id)

        def write(session: Session) -> CategoryDiscoveryRecord:
            if changes:
                session.execute(update(SqlCategoryDiscovery).where(*where).values(**changes))
            row = session.scalars(select(SqlCategoryDiscovery).where(*where)).one_or_none()
            if row is None:
                raise KeyError(discovery_id)
            return _to_model(CategoryDiscoveryRecord, row)

        return self._write("update_category_discovery", write)

    # Domain scopes

    def upsert_domain_scope(self, config: DomainScopeConfig) -> DomainScopeConfig:
        """Store the agent's domain scope, replacing any earlier one."""
        _require_bound_workspace(config.workspace_id)
        values = _row_values(config)
        keys = ("workspace_id", "agent_id")

        def write(session: Session) -> None:
            cols = [k for k in values if k not in keys]
            dialect = self._engine.dialect.name
            if dialect == "mysql":
                stmt: Any = mysql_insert(SqlDomainScope)
            elif dialect == "sqlite":
                stmt = sqlite_insert(SqlDomainScope)
            else:
                stmt = pg_insert(SqlDomainScope)
            _finalize_upsert(dialect, session, stmt, values, keys, cols)

        self._write("upsert_domain_scope", write)
        return config

    def get_domain_scope(self, agent_id: str) -> DomainScopeConfig | None:
        """Return the domain scope configured for *agent_id*, if any."""
        clause = SqlDomainScope.agent_id == agent_id
        return self._get("get_domain_scope", SqlDomainScope, DomainScopeConfig, clause)

    # System notices

    def upsert_notice(self, notice: ProactiveSystemNotice) -> tuple[StoredSystemNotice, bool]:
        """Open *notice*, or refresh the open notice with the same dedupe key.

        A resolved notice is reopened, so a recurrence surfaces again. Returns
        ``(stored, opened)``, where ``opened`` is True unless an open notice with
        this key already existed.
        """
        _require_bound_workspace(notice.workspace_id)
        fields = {
            "dedupe_key": notice.dedupe_key,
            "agent_id": notice.agent_id,
            "kind": notice.kind.value,
            "title": notice.title,
            "summary": notice.detail,
            "details_json": notice.details,
            "action_url": notice.action_url,
            "source": notice.source,
            "error_code": None if notice.error_code is None else notice.error_code.value,
        }

        def write(session: Session) -> tuple[StoredSystemNotice, bool]:
            row = session.scalars(_notice_by_key(notice.dedupe_key)).one_or_none()
            if row is None:
                row = SqlSystemNotice(
                    id=uuid4().hex,
                    workspace_id=current_workspace_id(),
                    resolved=False,
                    created_at=notice.created_at,
                    updated_at=notice.created_at,
                    resolved_at=None,
                    **fields,
                )
                session.add(row)
                return _to_notice(row), True
            was_resolved = bool(row.resolved)
            for name, value in fields.items():
                setattr(row, name, value)
            row.updated_at = notice.created_at
            if was_resolved:
                row.created_at = notice.created_at
                row.resolved = False
                row.resolved_at = None
            return _to_notice(row), was_resolved

        return self._write("upsert_notice", write)

    def list_notices(
        self,
        *,
        agent_id: str | None = None,
        include_resolved: bool = False,
        limit: int = 100,
    ) -> list[StoredSystemNotice]:
        """Return up to *limit* notices, most recently updated first."""
        if limit < 1:
            raise ValueError("limit must be at least 1")
        filters = _equal_filters(SqlSystemNotice, agent_id=agent_id)
        if not include_resolved:
            filters.append(SqlSystemNotice.resolved.is_(False))
        stmt = (
            select(SqlSystemNotice)
            .where(*_in_workspace(SqlSystemNotice, *filters))
            .order_by(SqlSystemNotice.updated_at.desc(), SqlSystemNotice.id.desc())
            .limit(limit)
        )
        with self._session("list_notices") as session:
            return [_to_notice(r) for r in session.scalars(stmt)]

    def resolve_notice(
        self, notice_id: str, *, agent_id: str, now: int | None = None
    ) -> StoredSystemNotice | None:
        """Resolve one of *agent_id*'s notices, keeping the row.

        Returns the stored notice, or None if the agent has no such notice in the
        bound workspace. Resolving an already-resolved notice changes nothing.
        """
        ts = now_epoch() if now is None else now

        def write(session: Session) -> StoredSystemNotice | None:
            row = session.scalars(
                select(SqlSystemNotice).where(
                    *_in_workspace(
                        SqlSystemNotice,
                        SqlSystemNotice.id == notice_id,
                        SqlSystemNotice.agent_id == agent_id,
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            if not row.resolved:
                row.resolved = True
                row.resolved_at = ts
                row.updated_at = ts
            return _to_notice(row)

        return self._write("resolve_notice", write)


def _to_notice(row: SqlSystemNotice) -> StoredSystemNotice:
    return StoredSystemNotice(
        id=row.id,
        workspace_id=row.workspace_id,
        dedupe_key=row.dedupe_key,
        agent_id=row.agent_id,
        kind=row.kind,
        title=row.title,
        detail=row.summary,
        details=dict(row.details_json or {}),
        action_url=row.action_url,
        source=row.source,
        error_code=row.error_code,
        created_at=row.created_at,
        resolved=row.resolved,
        updated_at=row.updated_at,
        resolved_at=row.resolved_at,
    )


def _notice_by_key(dedupe_key: str) -> Any:
    return select(SqlSystemNotice).where(
        *_in_workspace(SqlSystemNotice, SqlSystemNotice.dedupe_key == dedupe_key)
    )


def _sweep_by_run(run_id: str) -> Any:
    return select(SqlSweepOutcome).where(
        *_in_workspace(SqlSweepOutcome, SqlSweepOutcome.run_id == run_id)
    )


def _discovery_by_key(agent_id: str, category_key: str) -> Any:
    return select(SqlCategoryDiscovery).where(
        *_in_workspace(
            SqlCategoryDiscovery,
            SqlCategoryDiscovery.agent_id == agent_id,
            SqlCategoryDiscovery.category_key == category_key,
        )
    )


def _active_watch(watch_id: str) -> tuple[Any, ...]:
    return _in_workspace(
        SqlLiveWatch,
        SqlLiveWatch.id == watch_id,
        SqlLiveWatch.state == LiveWatchState.ACTIVE.value,
    )


__all__ = ["ProactiveBase", "ProactiveStore"]
