"""End-to-end integration tests for Pillar 3 Goals, Tools, Specialists, and Server Wiring."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from omnigent.db import enum_codecs
from omnigent.db.db_models import SqlScheduledTask, current_workspace_id
from omnigent.db.utils import get_or_create_engine, now_epoch
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.sharing_policy import SharingPolicyProvider
from omnigent.omni_agents.goal_context import render_active_goals_context
from omnigent.omni_agents.goal_tools import GoalToolSet
from omnigent.omni_agents.goals import GoalStore
from omnigent.omni_agents.server_wiring import (
    ProjectAccessGoalResolver,
    register_omni_goals_from_project_store,
    scheduled_task_pauser,
)
from omnigent.omni_agents.specialists import (
    SpecialistAgentSpec,
    create_specialist_agent,
    list_specialist_agents,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ, AuthProvider, SharingMode
from omnigent.stores.project_store.access import DefaultProjectAccessProvider, Page
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

_STATUS_FOR_CODE = {
    ErrorCode.INVALID_INPUT: 400,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
}


class _HeaderAuthProvider(AuthProvider):
    """Minimal test auth provider reading X-Test-User header."""

    def get_user_id(self, request):  # type: ignore[override]
        return request.headers.get("X-Test-User", "owner@example.com")


class _GrantProvider(DefaultProjectAccessProvider):
    """Custom provider: in-memory grants, with paging over shared ids like a real store."""

    def __init__(self, grants: dict[tuple[str, str], int]) -> None:
        self._grants = grants

    def level(self, project, user_id):  # type: ignore[no-untyped-def]
        if project.user_id == user_id:
            return LEVEL_MANAGE
        return self._grants.get((project.id, user_id or ""))

    def levels(self, project_ids: Sequence[str], user_id: str) -> dict[str, int]:
        return {
            pid: self._grants[(pid, user_id)]
            for pid in project_ids
            if (pid, user_id) in self._grants
        }

    def shared_with_me(self, user_id: str, *, after: str | None, limit: int) -> Page[str]:
        ids = sorted(pid for (pid, uid) in self._grants if uid == user_id)
        start = ids.index(after) + 1 if after in ids else 0
        window = ids[start : start + limit]
        more = start + limit < len(ids)
        return Page(items=window, next_cursor=window[-1] if more and window else None)


class _FakeScheduledTasks:
    """Stand-in for the scheduled task store: only ``get`` and ``update`` are used."""

    def __init__(self, owners: dict[str, str], *, raise_on_update: bool = False) -> None:
        self.tasks = {
            task_id: SimpleNamespace(id=task_id, state="active", user_id=owner)
            for task_id, owner in owners.items()
        }
        self.updated: list[str] = []
        self._raise_on_update = raise_on_update

    def get(self, task_id: str):  # type: ignore[no-untyped-def]
        return self.tasks.get(task_id)

    def update(self, task_id: str, *, state: str, **_: Any):  # type: ignore[no-untyped-def]
        if self._raise_on_update:
            raise OmnigentError("forbidden", code=ErrorCode.FORBIDDEN)
        task = self.tasks[task_id]
        task.state = state
        self.updated.append(task_id)
        return task


def _exception_app() -> FastAPI:
    app = FastAPI()

    @app.exception_handler(OmnigentError)
    async def _handle_error(_req, exc: OmnigentError) -> JSONResponse:
        return JSONResponse(
            status_code=_STATUS_FOR_CODE.get(exc.code, 400),
            content={"detail": str(exc)},
        )

    return app


def _mount(
    app: FastAPI,
    db_uri: str,
    project_store: SqlAlchemyProjectStore,
    *,
    provider: Any = None,
    factory_enabled_for: Callable[[str | None], bool] | None = None,
    scheduled_task_store: Any = None,
) -> GoalStore | None:
    return register_omni_goals_from_project_store(
        app,
        auth_provider=_HeaderAuthProvider(),
        project_store=project_store,
        project_access_provider=provider or SqlProjectShareProvider(db_uri),
        factory_enabled_for=factory_enabled_for,
        scheduled_task_store=scheduled_task_store,
    )


def _share(db_uri: str, project_id: str, user_id: str, level: int) -> None:
    # Grants only take effect while the project has Factory on (which also creates its Lead),
    # so enable it first and grant through the provider the way the server does.
    project = SqlAlchemyProjectStore(db_uri).get_for_access([project_id])[project_id]
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project_id, actor_user_id=project.user_id, changes={"enabled": True}
    )
    SqlProjectShareProvider(db_uri).grant(project, user_id, level, actor=project.user_id)


def _seed_task(db_uri: str, *, agent_id: str, goal_id: str, owner: str, name: str) -> str:
    engine = get_or_create_engine(db_uri)
    task_id = uuid.uuid4().hex
    now = now_epoch()
    with Session(engine) as session:
        session.add(
            SqlScheduledTask(
                workspace_id=current_workspace_id(),
                id=task_id,
                name=name,
                prompt="Run check",
                rrule="FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
                user_id=owner,
                agent_id=agent_id,
                timezone="UTC",
                state=enum_codecs.encode_scheduled_task_state("active"),
                created_at=now,
                updated_at=now,
                goal_id=goal_id,
            )
        )
        session.commit()
    return task_id


def test_real_server_mounts_goals_routes_with_project_store_access(tmp_path) -> None:
    db_uri = f"sqlite:///{tmp_path / 'goals_integration.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    app = _exception_app()
    goal_store = _mount(app, db_uri, project_store, factory_enabled_for=lambda _uid: True)
    assert goal_store is not None

    owner_agent = project_store.create(uuid.uuid4().hex, "Reliability Agent", "owner@example.com")
    _share(db_uri, owner_agent.id, "editor@example.com", LEVEL_EDIT)
    _share(db_uri, owner_agent.id, "manager@example.com", LEVEL_MANAGE)

    client = TestClient(app)

    # Owner creates an agent goal and a personal cross-agent goal.
    r1 = client.post(
        f"/v1/omni-agents/{owner_agent.id}/goals",
        headers={"X-Test-User": "owner@example.com"},
        json={
            "title": "Keep mid-session errors under 1%",
            "description": "Track error rate across all sessions",
            "priority": "urgent",
        },
    )
    assert r1.status_code == 201, r1.text
    agent_goal = r1.json()
    assert agent_goal["agent_id"] == owner_agent.id
    assert agent_goal["agent_name"] == "Reliability Agent"

    r2 = client.post(
        "/v1/goals",
        headers={"X-Test-User": "owner@example.com"},
        json={"title": "Ship Q1 reliability milestones", "priority": "high"},
    )
    assert r2.status_code == 201, r2.text
    personal_goal = r2.json()
    assert personal_goal["agent_id"] is None

    # Editor can read shared agent goals via both endpoints, but cannot mutate them.
    r_ed_list = client.get(
        f"/v1/omni-agents/{owner_agent.id}/goals",
        headers={"X-Test-User": "editor@example.com"},
    )
    assert r_ed_list.status_code == 200
    assert len(r_ed_list.json()["data"]) == 1

    r_ed_global = client.get("/v1/goals", headers={"X-Test-User": "editor@example.com"})
    assert r_ed_global.status_code == 200
    # Editor sees the shared agent goal, NOT the owner's personal goal.
    assert [g["id"] for g in r_ed_global.json()["data"]] == [agent_goal["id"]]

    r_ed_write = client.patch(
        f"/v1/goals/{agent_goal['id']}",
        headers={"X-Test-User": "editor@example.com"},
        json={"title": "Unauthorized edit"},
    )
    assert r_ed_write.status_code == 403

    # Manager CAN update the shared agent goal.
    r_mgr_write = client.patch(
        f"/v1/goals/{agent_goal['id']}",
        headers={"X-Test-User": "manager@example.com"},
        json={"status": "achieved"},
    )
    assert r_mgr_write.status_code == 200
    assert r_mgr_write.json()["status"] == "achieved"

    # Unrelated user gets 404/403 and sees no goals.
    r_other = client.get("/v1/goals", headers={"X-Test-User": "stranger@example.com"})
    assert r_other.status_code == 200
    assert r_other.json()["data"] == []

    # Delete personal goal succeeds cleanly.
    r_del = client.delete(
        f"/v1/goals/{personal_goal['id']}",
        headers={"X-Test-User": "owner@example.com"},
    )
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True


def test_factory_off_hides_goal_routes_even_for_shared_grants(tmp_path) -> None:
    db_uri = f"sqlite:///{tmp_path / 'goals_factory_off.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    app = _exception_app()
    _mount(app, db_uri, project_store, factory_enabled_for=lambda _uid: False)

    agent = project_store.create(uuid.uuid4().hex, "Gated Agent", "owner@example.com")
    _share(db_uri, agent.id, "editor@example.com", LEVEL_EDIT)
    client = TestClient(app)

    for user in ("owner@example.com", "editor@example.com"):
        assert (
            client.get(
                f"/v1/omni-agents/{agent.id}/goals", headers={"X-Test-User": user}
            ).status_code
            == 404
        )
    assert client.get("/v1/goals", headers={"X-Test-User": "owner@example.com"}).status_code == 404


def test_resolver_owner_only_with_factory_off_and_owner_always_manages(tmp_path) -> None:
    db_uri = f"sqlite:///{tmp_path / 'resolver_off.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    agent = project_store.create(uuid.uuid4().hex, "Agent", "owner@example.com")
    _share(db_uri, agent.id, "editor@example.com", LEVEL_EDIT)
    resolver = ProjectAccessGoalResolver(
        project_store=project_store,
        project_access_provider=SqlProjectShareProvider(db_uri),
        factory_enabled_for=lambda _uid: False,
    )

    owner_access = resolver.resolve_agent("owner@example.com", agent.id)
    assert owner_access is not None and owner_access.is_owner
    assert owner_access.level == LEVEL_MANAGE
    assert resolver.resolve_agent("editor@example.com", agent.id) is None
    assert resolver.list_accessible_agents("editor@example.com") == []
    assert [a.agent_id for a in resolver.list_accessible_agents("owner@example.com")] == [agent.id]
    assert resolver.resolve_agent("owner@example.com", uuid.uuid4().hex) is None
    assert resolver.resolve_agent("owner@example.com", "not-a-uuid") is None


def test_ownerless_project_is_never_owned_by_an_authenticated_user(tmp_path) -> None:
    db_uri = f"sqlite:///{tmp_path / 'ownerless.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    ownerless = project_store.create(uuid.uuid4().hex, "Ownerless Agent", None)
    resolver = ProjectAccessGoalResolver(
        project_store=project_store,
        project_access_provider=DefaultProjectAccessProvider(),
        factory_enabled_for=lambda _uid: True,
    )

    # An authenticated caller does not become the owner of an ownerless project.
    assert resolver.resolve_agent("alice@example.com", ownerless.id) is None
    assert all(
        a.agent_id != ownerless.id for a in resolver.list_accessible_agents("alice@example.com")
    )

    # With auth disabled there is no caller to match, so the project is open as before.
    open_access = resolver.resolve_agent(None, ownerless.id)
    assert open_access is not None and open_access.is_owner

    app = _exception_app()
    _mount(
        app,
        db_uri,
        project_store,
        provider=DefaultProjectAccessProvider(),
        factory_enabled_for=lambda _uid: True,
    )
    client = TestClient(app)
    denied = client.post(
        f"/v1/omni-agents/{ownerless.id}/goals",
        headers={"X-Test-User": "alice@example.com"},
        json={"title": "Sneaky"},
    )
    assert denied.status_code == 403


def test_sharing_policy_caps_granted_levels_and_off_mode_removes_access(tmp_path) -> None:
    db_uri = f"sqlite:///{tmp_path / 'sharing_policy.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    agent = project_store.create(uuid.uuid4().hex, "Shared Agent", "owner@example.com")
    _share(db_uri, agent.id, "editor@example.com", LEVEL_EDIT)

    mode = {"value": SharingMode.READ_ONLY}
    state = SimpleNamespace(sharing_mode=lambda: mode["value"])
    policy = SharingPolicyProvider(
        SqlProjectShareProvider(db_uri), state=state, conversations=None
    )
    resolver = ProjectAccessGoalResolver(
        project_store=project_store,
        project_access_provider=policy,
        factory_enabled_for=lambda _uid: True,
    )

    # Read-only sharing caps the granted EDIT down to READ, so the editor cannot write goals.
    capped = resolver.resolve_agent("editor@example.com", agent.id)
    assert capped is not None
    assert capped.level == LEVEL_READ
    app = _exception_app()
    _mount(app, db_uri, project_store, provider=policy, factory_enabled_for=lambda _uid: True)
    client = TestClient(app)
    headers = {"X-Test-User": "editor@example.com"}
    assert client.get(f"/v1/omni-agents/{agent.id}/goals", headers=headers).status_code == 200
    assert (
        client.post(
            f"/v1/omni-agents/{agent.id}/goals", headers=headers, json={"title": "Nope"}
        ).status_code
        == 403
    )

    # Sharing switched off removes the editor's access entirely.
    mode["value"] = SharingMode.OFF
    assert resolver.resolve_agent("editor@example.com", agent.id) is None
    assert resolver.list_accessible_agents("editor@example.com") == []


def test_custom_provider_grants_read_only_and_lists_beyond_one_batch(tmp_path) -> None:
    db_uri = f"sqlite:///{tmp_path / 'custom_provider.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    agents = [
        project_store.create(uuid.uuid4().hex, f"Agent {i}", "owner@example.com")
        for i in range(205)
    ]
    provider = _GrantProvider({(a.id, "viewer@example.com"): LEVEL_READ for a in agents})
    resolver = ProjectAccessGoalResolver(
        project_store=project_store,
        project_access_provider=provider,
        factory_enabled_for=lambda _uid: True,
    )

    # Every shared agent comes back, across more than one 200-id levels batch.
    listed = resolver.list_accessible_agents("viewer@example.com")
    assert {a.agent_id for a in listed} == {a.id for a in agents}
    assert all(a.level == LEVEL_READ and not a.is_owner for a in listed)

    app = _exception_app()
    _mount(app, db_uri, project_store, provider=provider, factory_enabled_for=lambda _uid: True)
    client = TestClient(app)
    viewer = {"X-Test-User": "viewer@example.com"}
    assert client.get("/v1/goals", headers=viewer).status_code == 200
    assert (
        client.post(
            f"/v1/omni-agents/{agents[0].id}/goals", headers=viewer, json={"title": "No"}
        ).status_code
        == 403
    )


def test_goal_pause_pauses_only_tasks_the_actor_owns(tmp_path) -> None:
    db_uri = f"sqlite:///{tmp_path / 'pause_owner.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    app = _exception_app()
    shared = project_store.create(uuid.uuid4().hex, "Shared", "owner@example.com")
    _share(db_uri, shared.id, "manager@example.com", LEVEL_MANAGE)
    tasks = _FakeScheduledTasks({})
    _mount(
        app,
        db_uri,
        project_store,
        factory_enabled_for=lambda _uid: True,
        scheduled_task_store=tasks,
    )
    client = TestClient(app)
    goal = client.post(
        f"/v1/omni-agents/{shared.id}/goals",
        headers={"X-Test-User": "owner@example.com"},
        json={"title": "Keep uptime"},
    ).json()
    owner_task = _seed_task(
        db_uri, agent_id=shared.id, goal_id=goal["id"], owner="owner@example.com", name="Owner"
    )
    manager_task = _seed_task(
        db_uri, agent_id=shared.id, goal_id=goal["id"], owner="manager@example.com", name="Mgr"
    )
    tasks.tasks[owner_task] = SimpleNamespace(
        id=owner_task, state="active", user_id="owner@example.com"
    )
    tasks.tasks[manager_task] = SimpleNamespace(
        id=manager_task, state="active", user_id="manager@example.com"
    )

    # A Manager pausing the goal pauses only their own automation, never the owner's.
    paused = client.patch(
        f"/v1/goals/{goal['id']}",
        headers={"X-Test-User": "manager@example.com"},
        json={"status": "paused"},
    )
    assert paused.status_code == 200, paused.text
    assert tasks.updated == [manager_task]
    assert tasks.tasks[owner_task].state == "active"

    # The owner pausing it pauses their own task.
    client.patch(
        f"/v1/goals/{goal['id']}",
        headers={"X-Test-User": "owner@example.com"},
        json={"status": "paused"},
    )
    assert tasks.tasks[owner_task].state == "paused"


def test_scheduled_task_pauser_respects_ownership_and_store_errors() -> None:
    store = _FakeScheduledTasks({"mine": "alice@example.com", "theirs": "bob@example.com"})
    pause = scheduled_task_pauser(store)  # type: ignore[arg-type]

    assert pause("theirs", "alice@example.com") is False
    assert store.tasks["theirs"].state == "active"
    assert pause("missing", "alice@example.com") is False
    assert pause("mine", "alice@example.com") is True
    assert store.tasks["mine"].state == "paused"
    # With auth disabled there is no actor to check, so the task is paused.
    assert pause("theirs", None) is True

    refusing = scheduled_task_pauser(
        _FakeScheduledTasks({"mine": "alice@example.com"}, raise_on_update=True)  # type: ignore[arg-type]
    )
    assert refusing("mine", "alice@example.com") is False


def test_goal_tools_context_and_specialist_end_to_end_on_real_store(tmp_path) -> None:
    db_uri = f"sqlite:///{tmp_path / 'tools_e2e.db'}"
    engine = get_or_create_engine(db_uri)
    sm = sessionmaker(bind=engine)
    goal_store = GoalStore(engine=engine)
    tools = GoalToolSet(goal_store)

    parent_agent_id = uuid.uuid4().hex
    specialist = create_specialist_agent(
        sm,
        SpecialistAgentSpec(
            name="KPI Reliability Specialist",
            domain="kpi-reliability",
            description="Owns recurring KPI error monitoring and root-cause fixes",
            owner_user_id="owner@example.com",
            created_by_agent_id=parent_agent_id,
            initial_goals=("Keep mid-session error rate below 1%",),
        ),
        goal_store=goal_store,
    )
    assert specialist.sidebar_visible is True

    listed = list_specialist_agents(sm, owner_user_id="owner@example.com")
    assert [s.id for s in listed] == [specialist.id]

    # Agent creates a second urgent goal via GoalToolSet against the real GoalStore.
    created = tools.call(
        "omni_goal_create",
        {
            "title": "Eliminate top 5xx regression",
            "description": "Zero sustained 5xx spikes > 0.5%",
            "priority": "urgent",
        },
        caller_user_id="owner@example.com",
        current_agent_id=specialist.id,
        can_manage_agent=True,
    )
    assert created["goal"]["created_by"] == "agent"
    assert created["goal"]["agent_id"] == specialist.id

    # Verify omni_goal_list works end-to-end against real GoalStore (including personal + agent).
    listed_tools = tools.call(
        "omni_goal_list",
        {"include_personal": True},
        caller_user_id="owner@example.com",
        current_agent_id=specialist.id,
        can_manage_agent=True,
    )
    assert listed_tools["count"] == 2

    # Render active goals startup context from real GoalStore objects.
    goals = goal_store.list_agent_goals(specialist.id)
    rendered = render_active_goals_context(goals)
    assert "## Active Goals" in rendered
    assert "Eliminate top 5xx regression" in rendered
    assert "Keep mid-session error rate below 1%" in rendered
    assert rendered.index("Eliminate top 5xx regression") < rendered.index(
        "Keep mid-session error rate below 1%"
    )
