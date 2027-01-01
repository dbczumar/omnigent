"""First-class typed Goals model, SQLAlchemy store, and access-control helpers."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from sqlalchemy import Engine, and_, case, delete, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from omnigent.db import enum_codecs
from omnigent.db.db_models import (
    SqlGoal,
    SqlProject,
    SqlProjectTicket,
    SqlScheduledTask,
    current_workspace_id,
)
from omnigent.db.utils import (
    SchemaPolicy,
    get_or_create_engine,
    make_named_managed_session_maker,
    now_epoch,
    run_write_transaction,
)
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.server.auth import (
    LEVEL_MANAGE,
    LEVEL_READ,
    level_satisfies,
)
from omnigent.util.uuid import InvalidUuidError, nonsecret_uuid4_hex, normalize_uuid

_logger = logging.getLogger(__name__)

GoalStatus = Literal["active", "achieved", "paused", "archived"]
GoalPriority = Literal["urgent", "high", "normal", "low"]
GoalCreatedBy = Literal["user", "agent"]

GOAL_TITLE_MAX_CHARS = 256
GOAL_DESCRIPTION_MAX_CHARS = 16_384

GOAL_LIST_DEFAULT_LIMIT = 100
GOAL_LIST_MAX_LIMIT = 200

# Bounds every ``IN (...)`` list so statements stay well below SQLite's bind-variable limit.
GOAL_ID_BATCH_SIZE = 200

# Ticket stage classification used for indexed bulk goal counts.
DONE_STAGE_IDS: frozenset[str] = frozenset({"done", "completed", "closed"})
# Stages that are neither work to do nor work finished, so they count toward neither.
DROPPED_STAGE_IDS: frozenset[str] = frozenset({"dropped", "cancelled", "canceled"})
NEEDS_YOU_STAGE_IDS: frozenset[str] = frozenset(
    {"review", "needs_you", "waiting", "blocked", "approval"}
)

# Pauses one scheduled task for ``actor_user_id``; returns whether it paused the task.
PauseScheduledTask = Callable[[str, str | None], bool]


class _UnsetType:
    """Sentinel distinguishing omitted optional update fields from explicit ``None``."""


_UNSET = _UnsetType()


@dataclass(frozen=True)
class GoalCounts:
    """Aggregated work counts for one goal, computed via indexed ``GROUP BY`` queries."""

    active_tasks: int = 0
    done_tasks: int = 0
    needs_you_count: int = 0
    projects_count: int = 0


@dataclass(frozen=True)
class Goal:
    """A first-class outcome container scoped to an Omni Agent or personal cross-agent."""

    id: str
    agent_id: str | None
    owner_user_id: str | None
    title: str
    description: str | None
    status: GoalStatus
    priority: GoalPriority
    target_date: int | None
    created_by: GoalCreatedBy
    created_at: int
    updated_at: int
    counts: GoalCounts = field(default_factory=GoalCounts)


@dataclass(frozen=True)
class GoalPage:
    """One keyset page of goals; pass ``next_cursor`` back as ``cursor`` for the next page."""

    goals: list[Goal]
    has_more: bool = False
    next_cursor: str | None = None


@dataclass(frozen=True)
class GoalDeleteResult:
    """Outcome of deleting a goal; linked work items are unlinked, never deleted."""

    id: str
    deleted: bool
    unlinked_tasks: int
    unlinked_projects: int
    unlinked_automations: int


@dataclass(frozen=True)
class AgentGoalAccess:
    """Caller's resolved access level on an owning Omni Agent."""

    agent_id: str
    agent_name: str | None
    level: int
    is_owner: bool
    is_shared: bool = False


def can_read_agent_goals(access: AgentGoalAccess) -> bool:
    """Return whether *access* allows viewing an agent's goals."""
    return access.is_owner or level_satisfies(access.level, LEVEL_READ)


def can_write_agent_goals(access: AgentGoalAccess) -> bool:
    """Return whether *access* allows creating, updating, or deleting an agent's goals.

    Private agent owners have full CRUD. On shared agents, Managers
    (``LEVEL_MANAGE``) and owners have full CRUD, while Editors (``LEVEL_EDIT``)
    and Viewers can read goals and link tasks without mutating shared goals.
    """
    return access.is_owner or level_satisfies(access.level, LEVEL_MANAGE)


def can_manage_personal_goal(goal: Goal, user_id: str | None) -> bool:
    """Return whether *user_id* may modify a personal goal.

    Personal goals are owner-only. With auth disabled (``user_id`` is ``None``)
    every goal is open. An authenticated caller never matches an ownerless goal,
    so ``owner_user_id is None`` is not a wildcard.
    """
    if user_id is None:
        return True
    return goal.owner_user_id is not None and goal.owner_user_id == user_id


def can_read_personal_goal(goal: Goal, user_id: str | None) -> bool:
    """Return whether *user_id* may view a personal goal; personal goals are owner-only."""
    return can_manage_personal_goal(goal, user_id)


def require_agent_goal_read(access: AgentGoalAccess | None) -> AgentGoalAccess:
    """Assert the caller may read goals for an agent."""
    if access is None or not can_read_agent_goals(access):
        raise OmnigentError(
            "You do not have permission to view goals for this agent",
            code=ErrorCode.FORBIDDEN,
        )
    return access


def require_agent_goal_write(access: AgentGoalAccess | None) -> AgentGoalAccess:
    """Assert the caller may mutate goals for an agent."""
    if access is None or not can_write_agent_goals(access):
        raise OmnigentError(
            "Manager access is required to modify goals on this agent",
            code=ErrorCode.FORBIDDEN,
        )
    return access


def require_goal_read_access(
    goal: Goal, *, user_id: str | None, agent_access: AgentGoalAccess | None = None
) -> None:
    """Assert the caller may view *goal* (personal or agent-scoped)."""
    if goal.agent_id is None:
        if not can_read_personal_goal(goal, user_id):
            raise OmnigentError(
                "You do not have permission to view this goal", code=ErrorCode.FORBIDDEN
            )
        return
    require_agent_goal_read(agent_access)


def require_goal_write_access(
    goal: Goal, *, user_id: str | None, agent_access: AgentGoalAccess | None = None
) -> None:
    """Assert the caller may modify or delete *goal* (personal or agent-scoped)."""
    if goal.agent_id is None:
        if not can_manage_personal_goal(goal, user_id):
            raise OmnigentError(
                "Only the owner can modify this personal goal", code=ErrorCode.FORBIDDEN
            )
        return
    require_agent_goal_write(agent_access)


def _normalize_id(value: str, *, field_name: str) -> str:
    try:
        normalized = normalize_uuid(value)
    except InvalidUuidError as exc:
        msg = f"Invalid {field_name}: {value!r}"
        raise OmnigentError(msg, code=ErrorCode.INVALID_INPUT) from exc
    if normalized is None:
        msg = f"Invalid {field_name}: {value!r}"
        raise OmnigentError(msg, code=ErrorCode.INVALID_INPUT)
    return normalized


def _validate_title(title: str) -> str:
    cleaned = title.strip()
    if not cleaned:
        raise OmnigentError("Goal title must not be empty", code=ErrorCode.INVALID_INPUT)
    if len(cleaned) > GOAL_TITLE_MAX_CHARS:
        raise OmnigentError(
            f"Goal title exceeds {GOAL_TITLE_MAX_CHARS} characters", code=ErrorCode.INVALID_INPUT
        )
    return cleaned


def _validate_description(description: str | None) -> str | None:
    if description is not None and len(description) > GOAL_DESCRIPTION_MAX_CHARS:
        raise OmnigentError(
            f"Goal description exceeds {GOAL_DESCRIPTION_MAX_CHARS} characters",
            code=ErrorCode.INVALID_INPUT,
        )
    return description


def _validate_target_date(value: object) -> int | None:
    # The column stores an epoch int; a string would be persisted as-is, so reject it here.
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("target_date must be an integer epoch timestamp")
    return value


def _encode_enum(fn: object, value: str) -> int:
    try:
        return cast(int, fn(value))  # type: ignore[operator]
    except ValueError as exc:
        raise OmnigentError(str(exc), code=ErrorCode.INVALID_INPUT) from exc


def _clamp_limit(limit: int) -> int:
    return max(1, min(int(limit), GOAL_LIST_MAX_LIMIT))


def _id_batches(ids: Sequence[str]) -> list[list[str]]:
    unique_ids = list(dict.fromkeys(ids))
    return [
        unique_ids[start : start + GOAL_ID_BATCH_SIZE]
        for start in range(0, len(unique_ids), GOAL_ID_BATCH_SIZE)
    ]


@dataclass(frozen=True)
class _CursorKey:
    """Position of a page's last goal in the ``(priority, updated_at desc, id)`` order."""

    priority: int
    updated_at: int
    id: str


def _encode_cursor(row: SqlGoal) -> str:
    return f"{row.priority}.{row.updated_at}.{row.id}"


def _decode_cursor(raw: str) -> _CursorKey:
    invalid = OmnigentError("Invalid cursor", code=ErrorCode.INVALID_INPUT)
    parts = raw.split(".")
    if len(parts) != 3:
        raise invalid
    try:
        priority = int(parts[0])
        updated_at = int(parts[1])
        norm_id = normalize_uuid(parts[2])
    except (ValueError, InvalidUuidError) as exc:
        raise invalid from exc
    if norm_id is None:
        raise invalid
    return _CursorKey(priority=priority, updated_at=updated_at, id=norm_id)


def _after_cursor(key: _CursorKey):  # type: ignore[no-untyped-def]
    return or_(
        SqlGoal.priority > key.priority,
        and_(SqlGoal.priority == key.priority, SqlGoal.updated_at < key.updated_at),
        and_(
            SqlGoal.priority == key.priority,
            SqlGoal.updated_at == key.updated_at,
            SqlGoal.id > key.id,
        ),
    )


def _row_sort_key(row: SqlGoal) -> tuple[int, int, str]:
    return (row.priority, -row.updated_at, row.id)


def _row_to_goal(row: SqlGoal, counts: GoalCounts | None = None) -> Goal:
    return Goal(
        id=row.id,
        agent_id=row.agent_id,
        owner_user_id=row.owner_user_id,
        title=row.title,
        description=row.description,
        status=cast(GoalStatus, enum_codecs.decode_goal_status(row.status)),
        priority=cast(GoalPriority, enum_codecs.decode_goal_priority(row.priority)),
        target_date=row.target_date,
        created_by=cast(GoalCreatedBy, enum_codecs.decode_goal_created_by(row.created_by)),
        created_at=row.created_at,
        updated_at=row.updated_at,
        counts=counts if counts is not None else GoalCounts(),
    )


def _apply_status_filter(stmt, status: GoalStatus | None, include_archived: bool):  # type: ignore[no-untyped-def]
    if status is not None:
        status_code = _encode_enum(enum_codecs.encode_goal_status, status)
        return stmt.where(SqlGoal.status == status_code)
    if not include_archived:
        return stmt.where(SqlGoal.status != enum_codecs.GOAL_STATUS["archived"])
    return stmt


def _assert_agent_unchanged(
    row: SqlGoal,
    expected_agent_id: str | _UnsetType | None,
    norm_expected_agent_id: str | None,
) -> None:
    """Reject a write whose caller authorized against an agent the goal no longer has."""
    if isinstance(expected_agent_id, _UnsetType):
        return
    if row.agent_id != norm_expected_agent_id:
        raise OmnigentError(
            "Goal was reassigned concurrently; reload it and retry",
            code=ErrorCode.CONFLICT,
        )


class GoalStore:
    """SQLAlchemy-backed store for agent-scoped and personal cross-agent goals.

    :param pause_scheduled_task: Called after a goal commits as paused, once per
        active linked scheduled task, with ``(task_id, actor_user_id)``. The callback
        owns the permission check and returns whether it paused the task. ``None``
        leaves linked scheduled tasks untouched.
    """

    def __init__(
        self,
        db_uri: str | None = None,
        *,
        engine: Engine | None = None,
        schema_policy: SchemaPolicy = "create",
        pause_scheduled_task: PauseScheduledTask | None = None,
    ) -> None:
        if engine is None:
            if db_uri is None:
                raise ValueError("Either db_uri or engine must be provided")
            engine = get_or_create_engine(db_uri, schema_policy=schema_policy)
        self._engine = engine
        self._pause_scheduled_task = pause_scheduled_task
        self._session_maker = make_named_managed_session_maker(
            engine,
            query_name_prefix="omnigent.omni_agents.goals",
        )

    def _load_counts(
        self,
        session: Session,
        goal_ids: Sequence[str],
        accessible_project_ids: Sequence[str] | None = None,
    ) -> dict[str, GoalCounts]:
        """Compute bulk counts for *goal_ids* with indexed ``GROUP BY`` queries.

        Each ticket and project belongs to exactly one project, so counts over disjoint
        project batches add up. With *accessible_project_ids* set, only those projects
        contribute, so work in projects the caller cannot read stays hidden.
        """
        if not goal_ids:
            return {}
        ws_id = current_workspace_id()
        goal_batches = _id_batches(goal_ids)
        project_batches: list[list[str] | None] = (
            [None]
            if accessible_project_ids is None
            else [list(batch) for batch in _id_batches(accessible_project_ids)]
        )

        ticket_totals: dict[str, list[int]] = {}
        project_totals: dict[str, int] = {}
        for goal_batch in goal_batches:
            for project_batch in project_batches:
                ticket_stmt = (
                    select(
                        SqlProjectTicket.goal_id,
                        func.sum(
                            case(
                                (
                                    SqlProjectTicket.stage_id.notin_(
                                        DONE_STAGE_IDS | DROPPED_STAGE_IDS
                                    ),
                                    1,
                                ),
                                else_=0,
                            )
                        ),
                        func.sum(
                            case((SqlProjectTicket.stage_id.in_(DONE_STAGE_IDS), 1), else_=0)
                        ),
                        func.sum(
                            case((SqlProjectTicket.stage_id.in_(NEEDS_YOU_STAGE_IDS), 1), else_=0)
                        ),
                    )
                    .where(
                        SqlProjectTicket.workspace_id == ws_id,
                        SqlProjectTicket.goal_id.in_(goal_batch),
                    )
                    .group_by(SqlProjectTicket.goal_id)
                )
                if project_batch is not None:
                    ticket_stmt = ticket_stmt.where(SqlProjectTicket.project_id.in_(project_batch))
                for gid, active, done, needs_you in session.execute(ticket_stmt):
                    if gid is None:
                        continue
                    totals = ticket_totals.setdefault(gid, [0, 0, 0])
                    totals[0] += int(active or 0)
                    totals[1] += int(done or 0)
                    totals[2] += int(needs_you or 0)

                project_stmt = (
                    select(SqlProject.goal_id, func.count())
                    .where(SqlProject.workspace_id == ws_id, SqlProject.goal_id.in_(goal_batch))
                    .group_by(SqlProject.goal_id)
                )
                if project_batch is not None:
                    project_stmt = project_stmt.where(SqlProject.id.in_(project_batch))
                for gid, cnt in session.execute(project_stmt):
                    if gid is not None:
                        project_totals[gid] = project_totals.get(gid, 0) + int(cnt or 0)

        return {
            gid: GoalCounts(
                active_tasks=ticket_totals.get(gid, [0, 0, 0])[0],
                done_tasks=ticket_totals.get(gid, [0, 0, 0])[1],
                needs_you_count=ticket_totals.get(gid, [0, 0, 0])[2],
                projects_count=project_totals.get(gid, 0),
            )
            for gid in dict.fromkeys(goal_ids)
        }

    def create_goal(
        self,
        *,
        title: str,
        agent_id: str | None = None,
        owner_user_id: str | None = None,
        description: str | None = None,
        status: GoalStatus = "active",
        priority: GoalPriority = "normal",
        target_date: int | None = None,
        created_by: GoalCreatedBy = "user",
    ) -> Goal:
        """Create and persist a new agent-scoped or personal cross-agent goal."""
        clean_title = _validate_title(title)
        clean_description = _validate_description(description)
        clean_target_date = _validate_target_date(target_date)
        norm_agent_id = (
            _normalize_id(agent_id, field_name="agent_id") if agent_id is not None else None
        )
        status_code = _encode_enum(enum_codecs.encode_goal_status, status)
        priority_code = _encode_enum(enum_codecs.encode_goal_priority, priority)
        created_by_code = _encode_enum(enum_codecs.encode_goal_created_by, created_by)
        goal_id = nonsecret_uuid4_hex()
        now = now_epoch()

        def _write(session: Session) -> Goal:
            row = SqlGoal(
                workspace_id=current_workspace_id(),
                id=goal_id,
                agent_id=norm_agent_id,
                owner_user_id=owner_user_id,
                title=clean_title,
                description=clean_description,
                status=status_code,
                priority=priority_code,
                target_date=clean_target_date,
                created_by=created_by_code,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            return _row_to_goal(row)

        return run_write_transaction(self._session_maker, "create_goal", _write)

    def get_goal(
        self,
        goal_id: str,
        *,
        include_counts: bool = True,
        accessible_project_ids: Sequence[str] | None = None,
    ) -> Goal | None:
        """Return one goal by id, or ``None`` if absent or malformed."""
        try:
            norm_id = normalize_uuid(goal_id)
        except InvalidUuidError:
            return None
        if norm_id is None:
            return None
        ws_id = current_workspace_id()
        with self._session_maker("get_goal") as session:
            row = session.execute(
                select(SqlGoal).where(SqlGoal.workspace_id == ws_id, SqlGoal.id == norm_id)
            ).scalar_one_or_none()
            if row is None:
                return None
            counts = (
                self._load_counts(session, [row.id], accessible_project_ids).get(row.id)
                if include_counts
                else None
            )
            return _row_to_goal(row, counts)

    def _list_page(
        self,
        query_name: str,
        scopes: Sequence[object],
        *,
        status: GoalStatus | None,
        include_archived: bool,
        include_counts: bool,
        limit: int,
        cursor: str | None,
        accessible_project_ids: Sequence[str] | None,
    ) -> GoalPage:
        """Page goals across *scopes*, one bounded query per scope, merged in list order.

        Each scope returns its own top ``limit + 1`` rows in keyset order, so the merged
        top ``limit + 1`` are exact even when scopes are split to keep ``IN`` lists small.
        """
        page_size = _clamp_limit(limit)
        cursor_key = _decode_cursor(cursor) if cursor is not None else None
        ws_id = current_workspace_id()
        with self._session_maker(query_name) as session:
            candidates: dict[str, SqlGoal] = {}
            for scope in scopes:
                stmt = select(SqlGoal).where(SqlGoal.workspace_id == ws_id, scope)  # type: ignore[arg-type]
                stmt = _apply_status_filter(stmt, status, include_archived)
                if cursor_key is not None:
                    stmt = stmt.where(_after_cursor(cursor_key))
                stmt = stmt.order_by(
                    SqlGoal.priority.asc(), SqlGoal.updated_at.desc(), SqlGoal.id.asc()
                ).limit(page_size + 1)
                for row in session.execute(stmt).scalars():
                    candidates[row.id] = row

            ordered = sorted(candidates.values(), key=_row_sort_key)
            has_more = len(ordered) > page_size
            rows = ordered[:page_size]
            counts_by_id = (
                self._load_counts(session, [row.id for row in rows], accessible_project_ids)
                if include_counts and rows
                else {}
            )
            goals = [_row_to_goal(row, counts_by_id.get(row.id)) for row in rows]
            next_cursor = _encode_cursor(rows[-1]) if has_more and rows else None
        return GoalPage(goals=goals, has_more=has_more, next_cursor=next_cursor)

    def list_agent_goals_page(
        self,
        agent_id: str,
        *,
        status: GoalStatus | None = None,
        include_archived: bool = False,
        include_counts: bool = True,
        accessible_project_ids: Sequence[str] | None = None,
        limit: int = GOAL_LIST_DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> GoalPage:
        """Return one keyset page of goals belonging to one Omni Agent."""
        norm_agent_id = _normalize_id(agent_id, field_name="agent_id")
        return self._list_page(
            "list_agent_goals",
            [SqlGoal.agent_id == norm_agent_id],
            status=status,
            include_archived=include_archived,
            include_counts=include_counts,
            limit=limit,
            cursor=cursor,
            accessible_project_ids=accessible_project_ids,
        )

    def list_agent_goals(
        self,
        agent_id: str,
        *,
        status: GoalStatus | None = None,
        include_archived: bool = False,
        include_counts: bool = True,
        accessible_project_ids: Sequence[str] | None = None,
        limit: int = GOAL_LIST_DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> list[Goal]:
        """Return the goals on one page; see ``list_agent_goals_page`` for paging metadata."""
        return self.list_agent_goals_page(
            agent_id,
            status=status,
            include_archived=include_archived,
            include_counts=include_counts,
            accessible_project_ids=accessible_project_ids,
            limit=limit,
            cursor=cursor,
        ).goals

    def list_global_goals_page(
        self,
        *,
        user_id: str | None,
        accessible_agent_ids: Sequence[str] = (),
        status: GoalStatus | None = None,
        include_archived: bool = False,
        include_counts: bool = True,
        accessible_project_ids: Sequence[str] | None = None,
        limit: int = GOAL_LIST_DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> GoalPage:
        """Return one keyset page of personal cross-agent goals plus accessible agents' goals."""
        norm_agent_ids: list[str] = []
        for aid in accessible_agent_ids:
            try:
                norm_aid = normalize_uuid(aid)
            except InvalidUuidError:
                continue
            if norm_aid is not None:
                norm_agent_ids.append(norm_aid)

        personal_clause = (
            SqlGoal.agent_id.is_(None)
            if user_id is None
            else SqlGoal.agent_id.is_(None) & (SqlGoal.owner_user_id == user_id)
        )
        scopes: list[object] = [personal_clause]
        scopes.extend(SqlGoal.agent_id.in_(batch) for batch in _id_batches(norm_agent_ids))
        return self._list_page(
            "list_global_goals",
            scopes,
            status=status,
            include_archived=include_archived,
            include_counts=include_counts,
            limit=limit,
            cursor=cursor,
            accessible_project_ids=accessible_project_ids,
        )

    def list_global_goals(
        self,
        *,
        user_id: str | None,
        accessible_agent_ids: Sequence[str] = (),
        status: GoalStatus | None = None,
        include_archived: bool = False,
        include_counts: bool = True,
        accessible_project_ids: Sequence[str] | None = None,
        limit: int = GOAL_LIST_DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> list[Goal]:
        """Return the goals on one page; see ``list_global_goals_page`` for paging metadata."""
        return self.list_global_goals_page(
            user_id=user_id,
            accessible_agent_ids=accessible_agent_ids,
            status=status,
            include_archived=include_archived,
            include_counts=include_counts,
            accessible_project_ids=accessible_project_ids,
            limit=limit,
            cursor=cursor,
        ).goals

    def _pause_linked_tasks(self, task_ids: Sequence[str], actor_user_id: str | None) -> int:
        """Run the pause callback for each task after the goal commit; returns how many paused."""
        if self._pause_scheduled_task is None:
            return 0
        paused = 0
        for task_id in task_ids:
            try:
                if self._pause_scheduled_task(task_id, actor_user_id):
                    paused += 1
            except Exception:
                _logger.exception("Could not pause scheduled task %s for a paused goal", task_id)
        return paused

    def update_goal(
        self,
        goal_id: str,
        *,
        title: str | None = None,
        description: str | _UnsetType | None = _UNSET,
        status: GoalStatus | None = None,
        priority: GoalPriority | None = None,
        target_date: int | _UnsetType | None = _UNSET,
        agent_id: str | _UnsetType | None = _UNSET,
        owner_user_id: str | _UnsetType | None = _UNSET,
        expected_agent_id: str | _UnsetType | None = _UNSET,
        actor_user_id: str | None = None,
    ) -> Goal:
        """Update mutable fields on a goal.

        Transitioning ``status`` to ``"paused"`` pauses the goal's active linked
        scheduled tasks through the ``pause_scheduled_task`` callback, after the goal
        commits. ``expected_agent_id`` makes the write fail with ``CONFLICT`` if the
        goal was reassigned since the caller read it.
        """
        norm_id = _normalize_id(goal_id, field_name="goal_id")
        clean_title = _validate_title(title) if title is not None else None
        clean_description = (
            _validate_description(description) if not isinstance(description, _UnsetType) else None
        )
        clean_target_date = (
            _validate_target_date(target_date) if not isinstance(target_date, _UnsetType) else None
        )
        status_code = (
            _encode_enum(enum_codecs.encode_goal_status, status) if status is not None else None
        )
        priority_code = (
            _encode_enum(enum_codecs.encode_goal_priority, priority)
            if priority is not None
            else None
        )
        norm_agent_id = (
            _normalize_id(agent_id, field_name="agent_id")
            if not isinstance(agent_id, _UnsetType) and agent_id is not None
            else None
        )
        norm_expected_agent_id = (
            _normalize_id(expected_agent_id, field_name="expected_agent_id")
            if not isinstance(expected_agent_id, _UnsetType) and expected_agent_id is not None
            else None
        )
        ws_id = current_workspace_id()
        now = now_epoch()
        collect_pause_ids = status == "paused" and self._pause_scheduled_task is not None

        def _write(session: Session) -> tuple[Goal, list[str]]:
            row = session.execute(
                select(SqlGoal).where(SqlGoal.workspace_id == ws_id, SqlGoal.id == norm_id)
            ).scalar_one_or_none()
            if row is None:
                raise OmnigentError("Goal not found", code=ErrorCode.NOT_FOUND)
            _assert_agent_unchanged(row, expected_agent_id, norm_expected_agent_id)

            if clean_title is not None:
                row.title = clean_title
            if not isinstance(description, _UnsetType):
                row.description = clean_description
            if status_code is not None:
                row.status = status_code
            if priority_code is not None:
                row.priority = priority_code
            if not isinstance(target_date, _UnsetType):
                row.target_date = clean_target_date
            if not isinstance(agent_id, _UnsetType):
                row.agent_id = norm_agent_id
            if not isinstance(owner_user_id, _UnsetType):
                row.owner_user_id = owner_user_id
            row.updated_at = now

            pause_ids: list[str] = []
            if collect_pause_ids:
                pause_ids = list(
                    session.execute(
                        select(SqlScheduledTask.id).where(
                            SqlScheduledTask.workspace_id == ws_id,
                            SqlScheduledTask.goal_id == norm_id,
                            SqlScheduledTask.state == enum_codecs.SCHEDULED_TASK_STATE["active"],
                        )
                    ).scalars()
                )

            session.flush()
            counts = self._load_counts(session, [row.id]).get(row.id)
            return _row_to_goal(row, counts), pause_ids

        updated, pause_ids = run_write_transaction(self._session_maker, "update_goal", _write)
        if pause_ids:
            self._pause_linked_tasks(pause_ids, actor_user_id)
        return updated

    def delete_goal(
        self,
        goal_id: str,
        *,
        expected_agent_id: str | _UnsetType | None = _UNSET,
    ) -> GoalDeleteResult:
        """Delete a goal and atomically unlink all tasks, projects, and automations."""
        norm_id = _normalize_id(goal_id, field_name="goal_id")
        norm_expected_agent_id = (
            _normalize_id(expected_agent_id, field_name="expected_agent_id")
            if not isinstance(expected_agent_id, _UnsetType) and expected_agent_id is not None
            else None
        )
        ws_id = current_workspace_id()

        def _unlink(
            session: Session,
            model: type[SqlProjectTicket] | type[SqlProject] | type[SqlScheduledTask],
        ) -> int:
            res = cast(
                CursorResult[object],
                session.execute(
                    update(model)
                    .where(model.workspace_id == ws_id, model.goal_id == norm_id)
                    .values(goal_id=None)
                ),
            )
            return int(res.rowcount or 0)

        def _write(session: Session) -> GoalDeleteResult:
            row = session.execute(
                select(SqlGoal).where(SqlGoal.workspace_id == ws_id, SqlGoal.id == norm_id)
            ).scalar_one_or_none()
            if row is None:
                raise OmnigentError("Goal not found", code=ErrorCode.NOT_FOUND)
            _assert_agent_unchanged(row, expected_agent_id, norm_expected_agent_id)

            unlinked_tasks = _unlink(session, SqlProjectTicket)
            unlinked_projects = _unlink(session, SqlProject)
            unlinked_automations = _unlink(session, SqlScheduledTask)
            session.execute(
                delete(SqlGoal).where(SqlGoal.workspace_id == ws_id, SqlGoal.id == norm_id)
            )
            return GoalDeleteResult(
                id=norm_id,
                deleted=True,
                unlinked_tasks=unlinked_tasks,
                unlinked_projects=unlinked_projects,
                unlinked_automations=unlinked_automations,
            )

        return run_write_transaction(self._session_maker, "delete_goal", _write)
