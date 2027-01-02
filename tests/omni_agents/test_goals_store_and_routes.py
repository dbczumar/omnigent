"""Unit and FastAPI TestClient tests for first-class Omni Agent Goals."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session, undefer
from starlette.requests import HTTPConnection

from omnigent.db import enum_codecs
from omnigent.db.db_models import (
    SqlProject,
    SqlProjectTicket,
    SqlScheduledTask,
    current_workspace_id,
)
from omnigent.db.utils import clear_engine_cache, get_or_create_engine, now_epoch
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.goal_routes import create_omni_goals_router
from omnigent.omni_agents.goals import (
    GOAL_LIST_MAX_LIMIT,
    AgentGoalAccess,
    GoalStore,
    can_manage_personal_goal,
    can_read_personal_goal,
)
from omnigent.server.auth import (
    LEVEL_EDIT,
    LEVEL_MANAGE,
    LEVEL_OWNER,
    LEVEL_READ,
    AuthProvider,
)


def _uuid() -> str:
    return uuid.uuid4().hex


class _HeaderAuthProvider(AuthProvider):
    """Test auth provider reading the caller id from ``X-Test-User``."""

    def get_user_id(self, request: HTTPConnection) -> str | None:
        return request.headers.get("X-Test-User")


class _StubAccessResolver:
    """In-memory Omni Agent access map for route tests."""

    def __init__(self, grants: Mapping[tuple[str | None, str], AgentGoalAccess]) -> None:
        self._grants = dict(grants)

    def resolve_agent(self, user_id: str | None, agent_id: str) -> AgentGoalAccess | None:
        return self._grants.get((user_id, agent_id))

    def list_accessible_agents(self, user_id: str | None) -> Sequence[AgentGoalAccess]:
        return [access for (uid, _aid), access in self._grants.items() if uid == user_id]


def _seed_project(
    session: Session,
    *,
    name: str,
    goal_id: str | None = None,
    user_id: str | None = "alice@example.com",
) -> str:
    project_id = _uuid()
    now = now_epoch()
    session.add(
        SqlProject(
            workspace_id=current_workspace_id(),
            id=project_id,
            name=name,
            user_id=user_id,
            created_at=now,
            updated_at=now,
            goal_id=goal_id,
        )
    )
    return project_id


def _seed_ticket(
    session: Session,
    *,
    project_id: str,
    stage_id: str = "open",
    goal_id: str | None = None,
    title: str = "Task",
) -> str:
    ticket_id = _uuid()
    now = now_epoch()
    session.add(
        SqlProjectTicket(
            workspace_id=current_workspace_id(),
            project_id=project_id,
            id=ticket_id,
            title=title,
            description="Details",
            stage_id=stage_id,
            labels=[],
            related_ids=None,
            latest_update="",
            requested_by="alice@example.com",
            comment_count=0,
            next_event_position=1,
            created_at=now,
            updated_at=now,
            goal_id=goal_id,
        )
    )
    return ticket_id


def _seed_scheduled_task(
    session: Session,
    *,
    agent_id: str,
    goal_id: str | None = None,
    state: str = "active",
    name: str = "Nightly check",
) -> str:
    task_id = _uuid()
    now = now_epoch()
    session.add(
        SqlScheduledTask(
            workspace_id=current_workspace_id(),
            id=task_id,
            name=name,
            prompt="Run check",
            rrule="FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
            user_id="alice@example.com",
            agent_id=agent_id,
            timezone="UTC",
            state=enum_codecs.encode_scheduled_task_state(state),
            created_at=now,
            updated_at=now,
            goal_id=goal_id,
        )
    )
    return task_id


@pytest.fixture
def goal_store(tmp_path: Path) -> Iterator[GoalStore]:
    clear_engine_cache()
    db_uri = f"sqlite:///{tmp_path / 'goals.db'}"
    store = GoalStore(db_uri=db_uri)
    yield store
    clear_engine_cache()


def _make_client(
    store: GoalStore,
    grants: Mapping[tuple[str | None, str], AgentGoalAccess],
    *,
    enabled_for: Callable[[str | None], bool] | None = None,
) -> TestClient:
    app = FastAPI()

    @app.exception_handler(OmnigentError)
    async def _handle_error(_request: Request, exc: OmnigentError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"error": {"code": str(exc.code), "message": exc.message}},
        )

    app.include_router(
        create_omni_goals_router(
            _HeaderAuthProvider(),
            goal_store_getter=lambda: store,
            access_resolver=_StubAccessResolver(grants),
            enabled_for=enabled_for,
        )
    )
    return TestClient(app)


# ── Enum codecs ────────────────────────────────────────


def test_goal_enum_codecs_round_trip_and_reject_unknown() -> None:
    for table, enc, dec in (
        (enum_codecs.GOAL_STATUS, enum_codecs.encode_goal_status, enum_codecs.decode_goal_status),
        (
            enum_codecs.GOAL_PRIORITY,
            enum_codecs.encode_goal_priority,
            enum_codecs.decode_goal_priority,
        ),
        (
            enum_codecs.GOAL_CREATED_BY,
            enum_codecs.encode_goal_created_by,
            enum_codecs.decode_goal_created_by,
        ),
    ):
        for name, code in table.items():
            assert enc(name) == code
            assert dec(code) == name
        with pytest.raises(ValueError):
            enc("unknown_value")
        with pytest.raises(ValueError):
            dec(999)


# ── Store CRUD & bulk counts ───────────────────────────


def test_store_crud_agent_and_personal_goals(goal_store: GoalStore) -> None:
    agent_a = _uuid()
    agent_b = _uuid()

    g_agent = goal_store.create_goal(
        title="Cut p99 latency under 100ms",
        agent_id=agent_a,
        owner_user_id="alice@example.com",
        description="Track query hotspots and pool sizing.",
        priority="high",
        target_date=1_800_000_000,
        created_by="agent",
    )
    g_personal = goal_store.create_goal(
        title="Ship Q4 architecture review",
        agent_id=None,
        owner_user_id="alice@example.com",
        priority="urgent",
    )
    g_other_personal = goal_store.create_goal(
        title="Bob private goal",
        agent_id=None,
        owner_user_id="bob@example.com",
    )
    g_archived = goal_store.create_goal(
        title="Old archived goal",
        agent_id=agent_a,
        owner_user_id="alice@example.com",
        status="archived",
    )

    fetched = goal_store.get_goal(g_agent.id)
    assert fetched is not None
    assert fetched.title == "Cut p99 latency under 100ms"
    assert fetched.description == "Track query hotspots and pool sizing."
    assert fetched.priority == "high"
    assert fetched.created_by == "agent"
    assert fetched.agent_id == agent_a

    # Agent listing excludes archived by default.
    agent_goals = goal_store.list_agent_goals(agent_a)
    assert [g.id for g in agent_goals] == [g_agent.id]

    all_agent_goals = goal_store.list_agent_goals(agent_a, include_archived=True)
    assert {g.id for g in all_agent_goals} == {g_agent.id, g_archived.id}

    # Global listing returns personal goals for alice + accessible agents, excluding Bob's.
    global_goals = goal_store.list_global_goals(
        user_id="alice@example.com",
        accessible_agent_ids=[agent_a, agent_b],
    )
    assert [g.id for g in global_goals] == [g_personal.id, g_agent.id]
    assert g_other_personal.id not in {g.id for g in global_goals}

    # Update fields including explicit None clearing of description and target_date.
    updated = goal_store.update_goal(
        g_agent.id,
        title="Cut p99 latency under 80ms",
        description=None,
        target_date=None,
        status="achieved",
    )
    assert updated.title == "Cut p99 latency under 80ms"
    assert updated.description is None
    assert updated.target_date is None
    assert updated.status == "achieved"


def test_store_bulk_counts_and_zero_n_plus_one(goal_store: GoalStore) -> None:
    agent_id = _uuid()
    g1 = goal_store.create_goal(
        title="Goal One", agent_id=agent_id, owner_user_id="alice@example.com"
    )
    g2 = goal_store.create_goal(
        title="Goal Two", agent_id=agent_id, owner_user_id="alice@example.com"
    )
    g3 = goal_store.create_goal(
        title="Goal Empty", agent_id=agent_id, owner_user_id="alice@example.com"
    )

    with Session(goal_store._engine) as session:
        p1 = _seed_project(session, name="Proj 1", goal_id=g1.id)
        _seed_project(session, name="Proj 2", goal_id=g1.id)
        p3 = _seed_project(session, name="Proj 3", goal_id=g2.id)
        # g1: 2 active (open, review -> 1 needs_you), 2 done (done, cancelled), 2 projects
        _seed_ticket(session, project_id=p1, stage_id="open", goal_id=g1.id)
        _seed_ticket(session, project_id=p1, stage_id="review", goal_id=g1.id)
        _seed_ticket(session, project_id=p1, stage_id="done", goal_id=g1.id)
        # Dropped and cancelled work is neither active nor done, so it counts toward neither.
        _seed_ticket(session, project_id=p1, stage_id="cancelled", goal_id=g1.id)
        _seed_ticket(session, project_id=p1, stage_id="dropped", goal_id=g1.id)
        # g2: 1 active (in_progress), 0 done, 0 needs_you, 1 project
        _seed_ticket(session, project_id=p3, stage_id="in_progress", goal_id=g2.id)
        session.commit()

    executed_sql: list[str] = []

    def _capture(_conn, _cursor, statement, _params, _ctx, _many) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            executed_sql.append(statement)

    event.listen(goal_store._engine, "before_cursor_execute", _capture)
    try:
        listed = goal_store.list_agent_goals(agent_id)
    finally:
        event.remove(goal_store._engine, "before_cursor_execute", _capture)

    # Exactly 4 SELECTs total: 1 for goals + 3 bulk GROUP BY count queries
    # (tickets, projects, standalone omni task lifecycles) — zero N+1.
    assert len(executed_sql) == 4

    by_id = {g.id: g for g in listed}
    assert by_id[g1.id].counts.active_tasks == 2
    assert by_id[g1.id].counts.done_tasks == 1
    assert by_id[g1.id].counts.needs_you_count == 1
    assert by_id[g1.id].counts.projects_count == 2

    assert by_id[g2.id].counts.active_tasks == 1
    assert by_id[g2.id].counts.done_tasks == 0
    assert by_id[g2.id].counts.needs_you_count == 0
    assert by_id[g2.id].counts.projects_count == 1

    assert by_id[g3.id].counts.active_tasks == 0
    assert by_id[g3.id].counts.done_tasks == 0
    assert by_id[g3.id].counts.projects_count == 0


# ── Lifecycle side effects ─────────────────────────────


def _scheduled_task_states(store: GoalStore) -> dict[str, str]:
    with Session(store._engine) as session:
        return {
            row.id: enum_codecs.decode_scheduled_task_state(row.state)
            for row in session.execute(select(SqlScheduledTask)).scalars().all()
        }


def test_pausing_goal_without_callback_leaves_scheduled_tasks_untouched(
    goal_store: GoalStore,
) -> None:
    agent_id = _uuid()
    g_target = goal_store.create_goal(title="Target Goal", agent_id=agent_id)

    with Session(goal_store._engine) as session:
        t_active = _seed_scheduled_task(
            session, agent_id=agent_id, goal_id=g_target.id, state="active"
        )
        session.commit()

    updated = goal_store.update_goal(
        g_target.id, status="paused", actor_user_id="alice@example.com"
    )
    assert updated.status == "paused"
    # Without a callback the store never mutates scheduled_tasks itself.
    assert _scheduled_task_states(goal_store)[t_active] == "active"


def test_pausing_goal_calls_callback_once_per_active_linked_task(tmp_path: Path) -> None:
    clear_engine_cache()
    engine = get_or_create_engine(f"sqlite:///{tmp_path / 'goals_pause.db'}")
    calls: list[tuple[str, str | None]] = []

    def _pause(task_id: str, actor: str | None) -> bool:
        calls.append((task_id, actor))
        return True

    store = GoalStore(engine=engine, pause_scheduled_task=_pause)
    try:
        agent_id = _uuid()
        g_target = store.create_goal(title="Target Goal", agent_id=agent_id)
        g_other = store.create_goal(title="Other Goal", agent_id=agent_id)
        with Session(engine) as session:
            t_active = _seed_scheduled_task(
                session, agent_id=agent_id, goal_id=g_target.id, state="active"
            )
            t_deleted = _seed_scheduled_task(
                session, agent_id=agent_id, goal_id=g_target.id, state="deleted"
            )
            _seed_scheduled_task(session, agent_id=agent_id, goal_id=g_other.id, state="active")
            session.commit()

        updated = store.update_goal(
            g_target.id, status="paused", actor_user_id="alice@example.com"
        )
        assert updated.status == "paused"
        # Only the target goal's active task is offered to the callback, with the actor.
        assert calls == [(t_active, "alice@example.com")]
        # The store itself leaves the row alone; the callback decides.
        states = _scheduled_task_states(store)
        assert states[t_active] == "active"
        assert states[t_deleted] == "deleted"
    finally:
        clear_engine_cache()


def test_pause_callback_exception_does_not_fail_committed_goal_update(tmp_path: Path) -> None:
    clear_engine_cache()
    engine = get_or_create_engine(f"sqlite:///{tmp_path / 'goals_pause_err.db'}")

    def _boom(_task_id: str, _actor: str | None) -> bool:
        raise RuntimeError("scheduler unavailable")

    store = GoalStore(engine=engine, pause_scheduled_task=_boom)
    try:
        agent_id = _uuid()
        goal = store.create_goal(title="Target", agent_id=agent_id)
        with Session(engine) as session:
            _seed_scheduled_task(session, agent_id=agent_id, goal_id=goal.id, state="active")
            session.commit()
        updated = store.update_goal(goal.id, status="paused")
        assert updated.status == "paused"
    finally:
        clear_engine_cache()


def test_target_date_must_be_integer_epoch_at_store(goal_store: GoalStore) -> None:
    for bad in ("2027-01-01", 1.5, True):
        with pytest.raises(ValueError, match="target_date must be an integer epoch timestamp"):
            goal_store.create_goal(title="Bad date", target_date=bad)  # type: ignore[arg-type]

    goal = goal_store.create_goal(title="Good date", target_date=1_800_000_000)
    assert goal.target_date == 1_800_000_000
    with pytest.raises(ValueError, match="target_date must be an integer epoch timestamp"):
        goal_store.update_goal(goal.id, target_date="2027-01-01")  # type: ignore[arg-type]
    assert goal_store.get_goal(goal.id).target_date == 1_800_000_000  # type: ignore[union-attr]


def test_expected_agent_id_rejects_write_after_concurrent_reassignment(
    goal_store: GoalStore,
) -> None:
    agent_a = _uuid()
    agent_b = _uuid()
    goal = goal_store.create_goal(title="Reassign me", agent_id=agent_a)

    # The caller authorized against agent A, but the goal has since moved to agent B.
    goal_store.update_goal(goal.id, agent_id=agent_b)

    with pytest.raises(OmnigentError) as update_exc:
        goal_store.update_goal(goal.id, title="Stale write", expected_agent_id=agent_a)
    assert update_exc.value.code == ErrorCode.CONFLICT
    with pytest.raises(OmnigentError) as delete_exc:
        goal_store.delete_goal(goal.id, expected_agent_id=agent_a)
    assert delete_exc.value.code == ErrorCode.CONFLICT

    # Nothing was written by the rejected calls.
    current = goal_store.get_goal(goal.id)
    assert current is not None
    assert current.title == "Reassign me"
    assert current.agent_id == agent_b

    # The matching expectation goes through.
    assert (
        goal_store.update_goal(goal.id, title="Fresh write", expected_agent_id=agent_b).title
        == "Fresh write"
    )
    assert goal_store.delete_goal(goal.id, expected_agent_id=agent_b).deleted is True


def test_store_update_can_hand_goal_to_new_owner(goal_store: GoalStore) -> None:
    agent_id = _uuid()
    goal = goal_store.create_goal(title="Detach me", agent_id=agent_id, owner_user_id="creator")
    detached = goal_store.update_goal(
        goal.id, agent_id=None, owner_user_id="manager@example.com", expected_agent_id=agent_id
    )
    assert detached.agent_id is None
    assert detached.owner_user_id == "manager@example.com"


def test_personal_goal_access_helpers_deny_ownerless_goal_to_authenticated_users(
    goal_store: GoalStore,
) -> None:
    ownerless = goal_store.create_goal(title="No owner", owner_user_id=None)
    owned = goal_store.create_goal(title="Alice", owner_user_id="alice@example.com")

    # Authenticated callers never match an ownerless personal goal.
    assert not can_read_personal_goal(ownerless, "alice@example.com")
    assert not can_manage_personal_goal(ownerless, "alice@example.com")
    assert not can_manage_personal_goal(ownerless, "bob@example.com")
    # Auth disabled (no caller) keeps access to every personal goal.
    assert can_manage_personal_goal(ownerless, None)
    assert can_read_personal_goal(owned, "alice@example.com")
    assert not can_read_personal_goal(owned, "bob@example.com")

    # The global listing excludes ownerless goals for an authenticated caller.
    listed = goal_store.list_global_goals(user_id="alice@example.com")
    assert [g.id for g in listed] == [owned.id]


def test_counts_hide_work_in_inaccessible_projects_and_skip_dropped(
    goal_store: GoalStore,
) -> None:
    agent_id = _uuid()
    goal = goal_store.create_goal(title="Counted", agent_id=agent_id)
    with Session(goal_store._engine) as session:
        visible = _seed_project(session, name="Visible", goal_id=goal.id)
        private = _seed_project(session, name="Private", goal_id=goal.id)
        _seed_ticket(session, project_id=visible, stage_id="open", goal_id=goal.id)
        _seed_ticket(session, project_id=visible, stage_id="done", goal_id=goal.id)
        _seed_ticket(session, project_id=visible, stage_id="dropped", goal_id=goal.id)
        _seed_ticket(session, project_id=private, stage_id="open", goal_id=goal.id)
        _seed_ticket(session, project_id=private, stage_id="review", goal_id=goal.id)
        session.commit()

    unfiltered = goal_store.get_goal(goal.id)
    assert unfiltered is not None
    assert unfiltered.counts.active_tasks == 3
    assert unfiltered.counts.done_tasks == 1
    assert unfiltered.counts.projects_count == 2

    scoped = goal_store.get_goal(goal.id, accessible_project_ids=[visible])
    assert scoped is not None
    assert scoped.counts.active_tasks == 1
    assert scoped.counts.done_tasks == 1
    assert scoped.counts.needs_you_count == 0
    assert scoped.counts.projects_count == 1

    hidden = goal_store.list_agent_goals(agent_id, accessible_project_ids=[])[0]
    assert hidden.counts.active_tasks == 0
    assert hidden.counts.done_tasks == 0
    assert hidden.counts.projects_count == 0


def test_store_pagination_limit_cursor_and_has_more(goal_store: GoalStore) -> None:
    agent_id = _uuid()
    created = [goal_store.create_goal(title=f"Goal {i}", agent_id=agent_id) for i in range(5)]

    first = goal_store.list_agent_goals_page(agent_id, limit=2)
    assert len(first.goals) == 2
    assert first.has_more is True
    assert first.next_cursor is not None

    second = goal_store.list_agent_goals_page(agent_id, limit=2, cursor=first.next_cursor)
    assert len(second.goals) == 2
    assert second.has_more is True

    last = goal_store.list_agent_goals_page(agent_id, limit=2, cursor=second.next_cursor)
    assert len(last.goals) == 1
    assert last.has_more is False
    assert last.next_cursor is None

    seen = [g.id for page in (first, second, last) for g in page.goals]
    assert sorted(seen) == sorted(g.id for g in created)

    # Limits below 1 clamp up to 1; limits above the maximum clamp down.
    assert len(goal_store.list_agent_goals(agent_id, limit=0)) == 1
    assert len(goal_store.list_agent_goals(agent_id, limit=10_000)) == 5
    assert GOAL_LIST_MAX_LIMIT == 200

    with pytest.raises(OmnigentError) as exc_info:
        goal_store.list_agent_goals(agent_id, cursor="not-a-cursor")
    assert exc_info.value.code == ErrorCode.INVALID_INPUT


def test_global_pagination_spans_agent_id_batches(goal_store: GoalStore) -> None:
    # More accessible agents than one IN batch, so the scope is split across queries.
    agent_ids = [_uuid() for _ in range(205)]
    personal = goal_store.create_goal(title="Personal", owner_user_id="alice@example.com")
    agent_goal_ids = {
        goal_store.create_goal(
            title=f"Agent goal {idx}", agent_id=aid, owner_user_id="alice@example.com"
        ).id
        for idx, aid in enumerate(agent_ids)
    }

    page_one = goal_store.list_global_goals_page(
        user_id="alice@example.com", accessible_agent_ids=agent_ids, limit=500
    )
    assert len(page_one.goals) == GOAL_LIST_MAX_LIMIT
    assert page_one.has_more is True

    page_two = goal_store.list_global_goals_page(
        user_id="alice@example.com",
        accessible_agent_ids=agent_ids,
        limit=GOAL_LIST_MAX_LIMIT,
        cursor=page_one.next_cursor,
    )
    assert page_two.has_more is False
    ids = [g.id for g in page_one.goals] + [g.id for g in page_two.goals]
    assert len(ids) == len(set(ids)) == len(agent_goal_ids) + 1
    assert personal.id in ids


def test_goal_routes_list_reports_has_more_and_next_cursor(goal_store: GoalStore) -> None:
    agent_id = _uuid()
    grants = {
        ("alice@example.com", agent_id): AgentGoalAccess(
            agent_id=agent_id, agent_name="Agent", level=LEVEL_OWNER, is_owner=True
        ),
    }
    for idx in range(3):
        goal_store.create_goal(title=f"Goal {idx}", agent_id=agent_id)
    client = _make_client(goal_store, grants)

    first = client.get(
        f"/v1/omni-agents/{agent_id}/goals?limit=2",
        headers={"X-Test-User": "alice@example.com"},
    ).json()
    assert len(first["data"]) == 2
    assert first["has_more"] is True
    assert first["next_cursor"]

    second = client.get(
        f"/v1/omni-agents/{agent_id}/goals",
        params={"limit": 2, "cursor": first["next_cursor"]},
        headers={"X-Test-User": "alice@example.com"},
    ).json()
    assert len(second["data"]) == 1
    assert second["has_more"] is False
    assert second["next_cursor"] is None


def test_factory_off_answers_every_goal_route_with_404(goal_store: GoalStore) -> None:
    agent_id = _uuid()
    grants = {
        ("alice@example.com", agent_id): AgentGoalAccess(
            agent_id=agent_id, agent_name="Agent", level=LEVEL_OWNER, is_owner=True
        ),
    }
    goal = goal_store.create_goal(
        title="Hidden", agent_id=agent_id, owner_user_id="alice@example.com"
    )
    client = _make_client(goal_store, grants, enabled_for=lambda _uid: False)
    headers = {"X-Test-User": "alice@example.com"}

    assert client.get(f"/v1/omni-agents/{agent_id}/goals", headers=headers).status_code == 404
    assert (
        client.post(
            f"/v1/omni-agents/{agent_id}/goals", headers=headers, json={"title": "x"}
        ).status_code
        == 404
    )
    assert client.get("/v1/goals", headers=headers).status_code == 404
    assert client.post("/v1/goals", headers=headers, json={"title": "x"}).status_code == 404
    assert (
        client.patch(f"/v1/goals/{goal.id}", headers=headers, json={"title": "y"}).status_code
        == 404
    )
    assert client.delete(f"/v1/goals/{goal.id}", headers=headers).status_code == 404
    assert goal_store.get_goal(goal.id) is not None

    enabled = _make_client(goal_store, grants, enabled_for=lambda _uid: True)
    assert enabled.get("/v1/goals", headers=headers).status_code == 200


def test_unreadable_goal_is_404_and_readable_but_unmanageable_is_403(
    goal_store: GoalStore,
) -> None:
    shared_agent = _uuid()
    grants = {
        ("editor@example.com", shared_agent): AgentGoalAccess(
            agent_id=shared_agent, agent_name="Shared", level=LEVEL_EDIT, is_owner=False
        ),
    }
    shared_goal = goal_store.create_goal(title="Shared goal", agent_id=shared_agent)
    other_personal = goal_store.create_goal(title="Bob personal", owner_user_id="bob@example.com")
    ownerless = goal_store.create_goal(title="Ownerless personal", owner_user_id=None)
    client = _make_client(goal_store, grants)
    stranger = {"X-Test-User": "stranger@example.com"}
    editor = {"X-Test-User": "editor@example.com"}

    # A caller with no read access learns nothing: 404 for both verbs, and for missing ids.
    for goal_id in (shared_goal.id, other_personal.id, ownerless.id, _uuid()):
        assert (
            client.patch(f"/v1/goals/{goal_id}", headers=stranger, json={"title": "x"}).status_code
            == 404
        )
        assert client.delete(f"/v1/goals/{goal_id}", headers=stranger).status_code == 404

    # Bob's personal goal is invisible to everyone else, including an editor on a shared agent.
    assert (
        client.patch(
            f"/v1/goals/{other_personal.id}", headers=editor, json={"title": "x"}
        ).status_code
        == 404
    )
    assert client.delete(f"/v1/goals/{other_personal.id}", headers=editor).status_code == 404

    # An authenticated user cannot manage an ownerless personal goal either.
    assert (
        client.patch(f"/v1/goals/{ownerless.id}", headers=editor, json={"title": "x"}).status_code
        == 404
    )

    # Readable but not manageable: an editor on the shared agent gets 403.
    assert (
        client.patch(
            f"/v1/goals/{shared_goal.id}", headers=editor, json={"title": "x"}
        ).status_code
        == 403
    )
    assert client.delete(f"/v1/goals/{shared_goal.id}", headers=editor).status_code == 403
    assert goal_store.get_goal(shared_goal.id).title == "Shared goal"  # type: ignore[union-attr]


def test_route_detach_reassigns_owner_to_caller(goal_store: GoalStore) -> None:
    shared_agent = _uuid()
    grants = {
        ("creator@example.com", shared_agent): AgentGoalAccess(
            agent_id=shared_agent, agent_name="Shared", level=LEVEL_MANAGE, is_owner=False
        ),
        ("manager@example.com", shared_agent): AgentGoalAccess(
            agent_id=shared_agent, agent_name="Shared", level=LEVEL_MANAGE, is_owner=False
        ),
    }
    goal = goal_store.create_goal(
        title="Shared goal", agent_id=shared_agent, owner_user_id="creator@example.com"
    )
    client = _make_client(goal_store, grants)

    detached = client.patch(
        f"/v1/goals/{goal.id}",
        headers={"X-Test-User": "manager@example.com"},
        json={"agent_id": None},
    )
    assert detached.status_code == 200, detached.text
    assert detached.json()["agent_id"] is None
    assert detached.json()["owner_user_id"] == "manager@example.com"

    # The former creator no longer reads it; the manager now owns it as a personal goal.
    assert (
        client.patch(
            f"/v1/goals/{goal.id}",
            headers={"X-Test-User": "creator@example.com"},
            json={"title": "x"},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/v1/goals/{goal.id}",
            headers={"X-Test-User": "manager@example.com"},
            json={"title": "Mine"},
        ).status_code
        == 200
    )


def test_deleting_goal_unlinks_and_preserves_historical_work(goal_store: GoalStore) -> None:
    agent_id = _uuid()
    goal = goal_store.create_goal(title="Disposable Goal", agent_id=agent_id)

    with Session(goal_store._engine) as session:
        proj_id = _seed_project(session, name="Linked Project", goal_id=goal.id)
        t1 = _seed_ticket(session, project_id=proj_id, stage_id="open", goal_id=goal.id)
        t2 = _seed_ticket(session, project_id=proj_id, stage_id="done", goal_id=goal.id)
        auto_id = _seed_scheduled_task(session, agent_id=agent_id, goal_id=goal.id)
        session.commit()

    result = goal_store.delete_goal(goal.id)
    assert result.id == goal.id
    assert result.deleted is True
    assert result.unlinked_tasks == 2
    assert result.unlinked_projects == 1
    assert result.unlinked_automations == 1
    assert goal_store.get_goal(goal.id) is None

    # All historical rows still exist with goal_id == None.
    with Session(goal_store._engine) as session:
        tickets = (
            session.execute(select(SqlProjectTicket).options(undefer(SqlProjectTicket.goal_id)))
            .scalars()
            .all()
        )
        assert {t.id for t in tickets} == {t1, t2}
        assert all(t.goal_id is None for t in tickets)

        proj = session.execute(
            select(SqlProject).options(undefer(SqlProject.goal_id)).where(SqlProject.id == proj_id)
        ).scalar_one()
        assert proj.goal_id is None

        auto = session.execute(
            select(SqlScheduledTask)
            .options(undefer(SqlScheduledTask.goal_id))
            .where(SqlScheduledTask.id == auto_id)
        ).scalar_one()
        assert auto.goal_id is None


# ── FastAPI route & permission tests ───────────────────


def test_routes_crud_and_shared_agent_permissions(goal_store: GoalStore) -> None:
    shared_agent = _uuid()
    grants = {
        ("manager@example.com", shared_agent): AgentGoalAccess(
            agent_id=shared_agent,
            agent_name="Platform Agent",
            level=LEVEL_MANAGE,
            is_owner=False,
            is_shared=True,
        ),
        ("editor@example.com", shared_agent): AgentGoalAccess(
            agent_id=shared_agent,
            agent_name="Platform Agent",
            level=LEVEL_EDIT,
            is_owner=False,
            is_shared=True,
        ),
        ("viewer@example.com", shared_agent): AgentGoalAccess(
            agent_id=shared_agent,
            agent_name="Platform Agent",
            level=LEVEL_READ,
            is_owner=False,
            is_shared=True,
        ),
    }
    client = _make_client(goal_store, grants)

    # Manager creates a shared-agent goal.
    create_resp = client.post(
        f"/v1/omni-agents/{shared_agent}/goals",
        headers={"X-Test-User": "manager@example.com"},
        json={"title": "Zero P0 incidents", "priority": "urgent", "description": "SLO 99.99%"},
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    expected_fields = {
        "id",
        "agent_id",
        "agent_name",
        "owner_user_id",
        "title",
        "description",
        "status",
        "priority",
        "target_date",
        "created_by",
        "created_at",
        "updated_at",
        "active_tasks",
        "done_tasks",
        "needs_you_count",
        "projects_count",
    }
    assert set(created.keys()) == expected_fields
    assert created["agent_name"] == "Platform Agent"
    goal_id = created["id"]

    # Editor and Viewer can GET shared agent goals.
    for user in ("editor@example.com", "viewer@example.com"):
        list_resp = client.get(
            f"/v1/omni-agents/{shared_agent}/goals",
            headers={"X-Test-User": user},
        )
        assert list_resp.status_code == 200
        payload = list_resp.json()
        assert payload["object"] == "list"
        assert payload["has_more"] is False
        assert payload["next_cursor"] is None
        assert len(payload["data"]) == 1
        assert payload["data"][0]["id"] == goal_id

    # Editor CANNOT create, patch, or delete shared agent goals (403 FORBIDDEN).
    assert (
        client.post(
            f"/v1/omni-agents/{shared_agent}/goals",
            headers={"X-Test-User": "editor@example.com"},
            json={"title": "Unauthorized goal"},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/v1/goals/{goal_id}",
            headers={"X-Test-User": "editor@example.com"},
            json={"title": "Hijacked"},
        ).status_code
        == 403
    )
    assert (
        client.delete(
            f"/v1/goals/{goal_id}",
            headers={"X-Test-User": "editor@example.com"},
        ).status_code
        == 403
    )

    # Editor CAN create and manage their own personal cross-agent goal via /v1/goals.
    personal_resp = client.post(
        "/v1/goals",
        headers={"X-Test-User": "editor@example.com"},
        json={"title": "Personal cross-agent goal"},
    )
    assert personal_resp.status_code == 201
    personal_id = personal_resp.json()["id"]
    assert personal_resp.json()["agent_id"] is None

    # Manager cannot see Editor's personal goal, so the answer is 404 rather than 403.
    assert (
        client.patch(
            f"/v1/goals/{personal_id}",
            headers={"X-Test-User": "manager@example.com"},
            json={"title": "Nope"},
        ).status_code
        == 404
    )

    # Editor's global GET /v1/goals includes both their personal goal and shared agent goal.
    global_resp = client.get("/v1/goals", headers={"X-Test-User": "editor@example.com"})
    assert global_resp.status_code == 200
    assert {g["id"] for g in global_resp.json()["data"]} == {goal_id, personal_id}

    # Manager can PATCH and DELETE the shared-agent goal.
    patch_resp = client.patch(
        f"/v1/goals/{goal_id}",
        headers={"X-Test-User": "manager@example.com"},
        json={"status": "paused"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["status"] == "paused"

    del_resp = client.delete(
        f"/v1/goals/{goal_id}",
        headers={"X-Test-User": "manager@example.com"},
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True


# ── Performance test (< 1 s for 50 goals & 200 tasks) ──


def test_global_list_performance_50_goals_200_tasks(tmp_path: Path) -> None:
    clear_engine_cache()
    db_uri = f"sqlite:///{tmp_path / 'goals_perf.db'}"
    engine = get_or_create_engine(db_uri)
    store = GoalStore(engine=engine)
    try:
        agent_ids = [_uuid() for _ in range(5)]
        goal_ids: list[str] = []
        for idx in range(50):
            g = store.create_goal(
                title=f"Goal {idx}",
                agent_id=agent_ids[idx % len(agent_ids)] if idx % 5 != 0 else None,
                owner_user_id="alice@example.com",
                priority="normal",
            )
            goal_ids.append(g.id)

        stages = ("open", "in_progress", "review", "done")
        with Session(engine) as session:
            projects = [
                _seed_project(session, name=f"P{i}", goal_id=goal_ids[i % len(goal_ids)])
                for i in range(10)
            ]
            for t_idx in range(200):
                _seed_ticket(
                    session,
                    project_id=projects[t_idx % len(projects)],
                    stage_id=stages[t_idx % len(stages)],
                    goal_id=goal_ids[t_idx % len(goal_ids)],
                    title=f"Task {t_idx}",
                )
            session.commit()

        grants = {
            ("alice@example.com", aid): AgentGoalAccess(
                agent_id=aid,
                agent_name=f"Agent {i}",
                level=LEVEL_OWNER,
                is_owner=True,
            )
            for i, aid in enumerate(agent_ids)
        }
        # Tickets live in projects; the caller's accessible projects cover those.
        grants.update(
            {
                ("alice@example.com", pid): AgentGoalAccess(
                    agent_id=pid,
                    agent_name=f"Project {i}",
                    level=LEVEL_OWNER,
                    is_owner=True,
                )
                for i, pid in enumerate(projects)
            }
        )
        client = _make_client(store, grants)

        start = time.perf_counter()
        resp = client.get("/v1/goals", headers={"X-Test-User": "alice@example.com"})
        elapsed = time.perf_counter() - start

        assert resp.status_code == 200
        data = resp.json()["data"]
        assert len(data) == 50
        assert sum(g["active_tasks"] + g["done_tasks"] for g in data) == 200
        assert elapsed < 1.0, f"Global /v1/goals took {elapsed:.3f}s (budget < 1.0s)"
    finally:
        clear_engine_cache()


def test_store_rejects_empty_title_and_invalid_status(goal_store: GoalStore) -> None:
    with pytest.raises(OmnigentError) as exc_info:
        goal_store.create_goal(title="   ")
    assert exc_info.value.code == ErrorCode.INVALID_INPUT

    with pytest.raises(OmnigentError) as exc_info2:
        goal_store.create_goal(title="Valid", status="bogus")  # type: ignore[arg-type]
    assert exc_info2.value.code == ErrorCode.INVALID_INPUT
