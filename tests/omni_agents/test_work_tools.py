"""Tests for OmniWorkTools (sys_goal_* + sys_task_*) and Goals & Tasks chat wiring."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from omnigent.db.db_models import (
    DEFAULT_WORKSPACE_ID,
    SqlGoal,
    SqlProject,
    SqlProjectTicket,
    SqlScheduledTask,
    workspace_scope,
)
from omnigent.db.omni_agents_models import (
    SqlOmniHandoff,
    SqlOmniNeedsYouItem,
    SqlOmniSystemNotice,
    SqlOmniTaskLifecycle,
)
from omnigent.entities import Conversation
from omnigent.omni_agents.delete_confirmations import (
    DeleteConfirmations,
    DeleteDecision,
    DeleteOutcome,
    StoreGoalDeletes,
)
from omnigent.omni_agents.goals import GoalStore
from omnigent.omni_agents.routes import create_omni_agents_router
from omnigent.omni_agents.state_machine import TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore
from omnigent.omni_agents.work_tools import GOAL_TOOL_NAMES, TASK_TOOL_NAMES, OmniWorkTools
from omnigent.util.uuid import nonsecret_uuid4_hex

ALICE = "alice@example.com"
BOB = "bob@example.com"


class _HeaderAuth:
    def get_user_id(self, request: Any) -> str | None:
        return request.headers.get("X-Forwarded-Email")


def _conversation(
    *,
    conv_id: str | None = None,
    project_id: str | None = None,
) -> Conversation:
    now = int(time.time())
    cid = conv_id or nonsecret_uuid4_hex()
    return Conversation(
        id=cid,
        root_conversation_id=cid,
        title="Open-ended investigation",
        created_at=now,
        updated_at=now,
        project_id=project_id,
    )


def _build_stores(
    tmp_path: Path,
) -> tuple[GoalStore, SqlAlchemyOmniOrchestrationStore, TaskStateMachine]:
    engine = create_engine(f"sqlite:///{tmp_path / 'work_tools.db'}")
    for model in (
        SqlGoal,
        SqlProject,
        SqlProjectTicket,
        SqlScheduledTask,
        SqlOmniTaskLifecycle,
        SqlOmniHandoff,
        SqlOmniSystemNotice,
        SqlOmniNeedsYouItem,
    ):
        model.__table__.create(engine, checkfirst=True)
    goal_store = GoalStore(engine=engine)
    orch_store = SqlAlchemyOmniOrchestrationStore(engine)
    state_machine = TaskStateMachine(orch_store)
    return goal_store, orch_store, state_machine


@pytest.mark.asyncio
async def test_work_tools_advertise_only_for_agent_sessions(tmp_path: Path) -> None:
    goal_store, orch_store, state_machine = _build_stores(tmp_path)
    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        session_owner=lambda _c: ALICE,
    )

    agent_conv = _conversation(project_id=nonsecret_uuid4_hex())
    plain_conv = _conversation(project_id=None)

    assert provider.applies(agent_conv) is True
    assert provider.applies(plain_conv) is False

    tool_names = {t["name"] for t in provider.tools()}
    assert tool_names == GOAL_TOOL_NAMES | TASK_TOOL_NAMES
    for spec in provider.tools():
        assert "inputSchema" in spec and isinstance(spec["inputSchema"], dict)

    rejected = await provider.call(plain_conv, "sys_goal_list", {})
    assert rejected["isError"] is True


@pytest.mark.asyncio
async def test_chat_goal_and_task_lifecycle_updates_goal_counts_and_unlinks_on_delete(
    tmp_path: Path,
) -> None:
    goal_store, orch_store, state_machine = _build_stores(tmp_path)
    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        session_owner=lambda _c: ALICE,
    )
    agent_id = nonsecret_uuid4_hex()
    chat_id = nonsecret_uuid4_hex()
    conv = _conversation(conv_id=chat_id, project_id=agent_id)

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        created_goal = await provider.call(
            conv,
            "sys_goal_create",
            {
                "title": "Eliminate flaky checkout timeouts",
                "description": "Root-cause and fix timeout spikes across checkout.",
                "priority": "high",
            },
        )
        assert created_goal["isError"] is False, created_goal
        goal_id = json.loads(created_goal["result"]["output"])["goal"]["id"]

        created_task = await provider.call(
            conv,
            "sys_task_create",
            {
                "title": "Initial investigation: trace checkout timeout logs",
                "goal_id": goal_id,
                "change_summary": "Started tracing p99 checkout failures from chat.",
                "priority": "high",
            },
        )
        assert created_task["isError"] is False, created_task
        task_payload = json.loads(created_task["result"]["output"])["task"]
        task_id = task_payload["id"]
        assert task_payload["goal_id"] == goal_id
        assert task_payload["requester_session_id"] == chat_id
        assert task_payload["source_url"] == f"/c/{chat_id}"
        assert task_payload["chat_url"] == f"/c/{chat_id}"

        # GoalCounts must include standalone omni_task_lifecycles rows.
        goal_with_counts = goal_store.get_goal(goal_id)
        assert goal_with_counts is not None
        assert goal_with_counts.counts is not None
        assert goal_with_counts.counts.active_tasks == 1
        assert goal_with_counts.counts.done_tasks == 0

        # Transition queued -> running -> done and verify counts follow.
        running = await provider.call(
            conv,
            "sys_task_update",
            {
                "task_id": task_id,
                "state": "running",
                "change_summary": "Isolated slow lock in payment webhook",
            },
        )
        assert running["isError"] is False, running
        done = await provider.call(
            conv,
            "sys_task_update",
            {
                "task_id": task_id,
                "state": "done",
                "change_summary": "Documented root cause and follow-up plan",
                "result_summary": "Retry lock contention causes 5s stalls.",
            },
        )
        assert done["isError"] is False, done

        goal_after_done = goal_store.get_goal(goal_id)
        assert goal_after_done is not None and goal_after_done.counts is not None
        assert goal_after_done.counts.active_tasks == 0
        assert goal_after_done.counts.done_tasks == 1

        # The tool only asks; the person's approval deletes the Goal, which unlinks
        # omni_task_lifecycles without deleting the task.
        asked = await provider.call(conv, "sys_goal_delete", {"goal_id": goal_id})
        assert asked["isError"] is False, asked
        asked_body = json.loads(asked["result"]["output"])
        assert asked_body["status"] == "pending_user_confirmation"
        assert asked_body["deleted"] is False and asked_body["blocking"] is False
        assert goal_store.get_goal(goal_id) is not None
        confirmations = DeleteConfirmations(orch_store, goals=StoreGoalDeletes(goal_store, None))
        decided = confirmations.decide(
            ALICE, ALICE, asked_body["confirmation_id"], DeleteDecision.APPROVE
        )
        assert decided.outcome is DeleteOutcome.DELETED
        assert goal_store.get_goal(goal_id) is None

        listed = await provider.call(conv, "sys_task_list", {})
        assert listed["isError"] is False
        tasks = json.loads(listed["result"]["output"])["tasks"]
        assert [t["id"] for t in tasks] == [task_id]
        assert tasks[0]["goal_id"] is None


@pytest.mark.asyncio
async def test_task_create_rejects_cross_agent_and_other_users_personal_goals(
    tmp_path: Path,
) -> None:
    goal_store, orch_store, state_machine = _build_stores(tmp_path)
    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        session_owner=lambda _c: ALICE,
    )
    agent_a = nonsecret_uuid4_hex()
    agent_b = nonsecret_uuid4_hex()
    conv_a = _conversation(project_id=agent_a)

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        other_agent_goal = goal_store.create_goal(title="Agent B goal", agent_id=agent_b)
        other_user_goal = goal_store.create_goal(title="Bob personal goal", owner_user_id=BOB)

        r1 = await provider.call(
            conv_a,
            "sys_task_create",
            {"title": "Sneaky link", "goal_id": other_agent_goal.id},
        )
        assert r1["isError"] is True
        assert "another agent" in r1["result"]["output"]

        r2 = await provider.call(
            conv_a,
            "sys_task_create",
            {"title": "Sneaky personal link", "goal_id": other_user_goal.id},
        )
        assert r2["isError"] is True
        assert "another user" in r2["result"]["output"]


@pytest.mark.asyncio
async def test_factory_tasks_route_enriches_goal_and_chat_source(tmp_path: Path) -> None:
    goal_store, orch_store, state_machine = _build_stores(tmp_path)
    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        session_owner=lambda _c: ALICE,
    )
    agent_id = nonsecret_uuid4_hex()
    chat_id = nonsecret_uuid4_hex()
    conv = _conversation(conv_id=chat_id, project_id=agent_id)

    app = FastAPI()
    app.state.goal_store = goal_store
    app.include_router(
        create_omni_agents_router(
            store=orch_store,
            state_machine=state_machine,
            auth_provider=_HeaderAuth(),  # type: ignore[arg-type]
        ),
        prefix="/v1",
    )

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        g_res = await provider.call(
            conv,
            "sys_goal_create",
            {"title": "Stabilize ingestion pipeline"},
        )
        goal_id = json.loads(g_res["result"]["output"])["goal"]["id"]

        t_res = await provider.call(
            conv,
            "sys_task_create",
            {
                "title": "Audit ingestion lag alerts",
                "goal_id": goal_id,
                "change_summary": "Checking broker consumer lag metrics",
            },
        )
        task_id = json.loads(t_res["result"]["output"])["task"]["id"]

        client = TestClient(app)
        resp = client.get(
            "/v1/factory/tasks",
            params={"agent_id": agent_id, "goal_id": goal_id},
            headers={"X-Forwarded-Email": ALICE},
        )
        assert resp.status_code == 200, resp.text
        tasks = resp.json()["tasks"]
        assert len(tasks) == 1
        row = tasks[0]
        assert row["id"] == task_id
        assert row["lifecycle_state"] == "queued"
        assert row["stage"] == {
            "id": "queued",
            "name": "Queued",
            "is_complete": False,
            "outcome": None,
        }
        assert row["canceled"] is False
        assert row["needs_you"] is False
        assert row["latest_update"] == "Checking broker consumer lag metrics"
        assert row["goal"] == {
            "id": goal_id,
            "title": "Stabilize ingestion pipeline",
            "status": "active",
        }
        assert row["source"]["kind"] == "chat"
        assert row["source"]["name"] == "Chat"
        assert row["source"]["url"] == f"/c/{chat_id}"
        assert row["requester_session_id"] == chat_id

        detail = client.get(
            f"/v1/factory/tasks/{task_id}",
            headers={"X-Forwarded-Email": ALICE},
        )
        assert detail.status_code == 200
        assert detail.json()["task"]["goal"]["id"] == goal_id
        assert detail.json()["task"]["source"]["url"] == f"/c/{chat_id}"


def test_app_goals_context_provider_loads_agent_and_personal_goals_with_iso_target_date(
    tmp_path: Path,
) -> None:
    from omnigent.omni_agents.guidance import (
        GuidanceAudience,
        OmniGuidanceProvider,
        SessionGuidanceTarget,
    )
    from omnigent.omni_agents.learning_app_mount import _AppGoalsContextProvider

    goal_store, _orch_store, _state_machine = _build_stores(tmp_path)
    app = FastAPI()
    app.state.goal_store = goal_store
    agent_id = nonsecret_uuid4_hex()

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        goal_store.create_goal(
            title="Reduce deploy time",
            agent_id=agent_id,
            description="Under 5 minutes p95",
            target_date=1777593600,  # 2026-05-01T00:00:00Z
        )
        goal_store.create_goal(
            title="Weekly Q2 audit",
            owner_user_id=ALICE,
        )
        goal_store.create_goal(
            title="Bob secret goal",
            owner_user_id=BOB,
        )

        provider = _AppGoalsContextProvider(app)
        active = provider.active_goals(agent_id, person=ALICE)
        titles = [g.title for g in active]
        assert "Reduce deploy time" in titles
        assert "Weekly Q2 audit" in titles
        assert "Bob secret goal" not in titles
        deploy_goal = next(g for g in active if g.title == "Reduce deploy time")
        assert deploy_goal.target_date == "2026-05-01"

        conv = _conversation(project_id=agent_id)
        guidance = OmniGuidanceProvider(
            target_for=lambda _c: SessionGuidanceTarget(
                audience=GuidanceAudience.FRONT_CHAT, agent_id=agent_id, person=ALICE
            ),
            goals=provider,
        )
        rendered = guidance.current_instructions(conv)
        assert rendered is not None
        assert "Reduce deploy time" in rendered
        assert "2026-05-01" in rendered


def test_reconciler_skips_chat_tracked_running_tasks_without_worker_session(
    tmp_path: Path,
) -> None:
    from omnigent.omni_agents.models import TaskLifecycleState
    from omnigent.omni_agents.plain_execution import PlainTaskDispatcher
    from omnigent.omni_agents.reconciler import OmniOrchestrationReconciler

    _goal_store, orch_store, state_machine = _build_stores(tmp_path)
    launched: list[str] = []

    class _RecordingLauncher:
        def launch(self, task: object, **_kwargs: object) -> object:
            launched.append(getattr(task, "id", ""))
            raise AssertionError("Reconciler must not launch a worker for a chat-tracked task")

    dispatcher = PlainTaskDispatcher(
        state_machine,
        store=orch_store,
        worker_launcher=_RecordingLauncher(),  # type: ignore[arg-type]
    )
    reconciler = OmniOrchestrationReconciler(orch_store, state_machine, dispatcher=dispatcher)
    agent_id = nonsecret_uuid4_hex()

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        task = state_machine.create_task(
            owner_user_id=ALICE,
            agent_id=agent_id,
            project_id=agent_id,
            title="Chat-tracked investigation",
            change_summary="Started in chat",
        )
        state_machine.transition_task(
            task.id,
            TaskLifecycleState.RUNNING,
            change_summary="Checking metrics in chat",
        )
        report = reconciler.reconcile_once(now=task.last_progress_at + 86_400)
        assert report.scanned == 0
        assert report.restarted_task_ids == []
        assert report.stuck_task_ids == []
        assert launched == []
        refreshed = orch_store.get_task(task.id)
        assert refreshed is not None and refreshed.state == TaskLifecycleState.RUNNING


@pytest.mark.asyncio
async def test_work_tools_do_not_bind_another_users_session_as_requester(
    tmp_path: Path,
) -> None:
    goal_store, orch_store, state_machine = _build_stores(tmp_path)
    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        session_owner=lambda _c: BOB,
    )
    agent_id = nonsecret_uuid4_hex()
    bobs_chat = _conversation(project_id=agent_id)

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        res = await provider.call(
            bobs_chat,
            "sys_task_create",
            {"title": "Alice action in Bob shared chat"},
            actor={"run_as": ALICE},
        )
        assert res["isError"] is False, res
        task = json.loads(res["result"]["output"])["task"]
        assert task["owner_user_id"] == ALICE
        assert task["requester_session_id"] is None
        assert task["source_url"] is None


@pytest.mark.asyncio
async def test_work_tools_enforce_level_cap_side_chat_and_session_gate(
    tmp_path: Path,
) -> None:
    from omnigent.factory.notifications import LEVEL_CAP_ACTOR_KEY
    from omnigent.server.auth import LEVEL_EDIT, LEVEL_READ
    from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

    goal_store, orch_store, state_machine = _build_stores(tmp_path)

    class _FakeSessions:
        def __init__(self, active_agent_id: str) -> None:
            self._active = active_agent_id

        def agent(self, conversation: Conversation) -> tuple[str, bool, str | None] | None:
            if conversation.project_id == self._active:
                return (self._active, False, ALICE)
            return None

        def level(self, agent_id: str, person: str | None) -> int | None:
            del agent_id, person
            return LEVEL_EDIT

    active_agent = nonsecret_uuid4_hex()
    plain_project = nonsecret_uuid4_hex()
    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        session_owner=lambda _c: ALICE,
        sessions=_FakeSessions(active_agent),
    )

    assert provider.applies(_conversation(project_id=active_agent)) is True
    assert provider.applies(_conversation(project_id=plain_project)) is False

    conv = _conversation(project_id=active_agent)
    side_chat = Conversation(
        id=nonsecret_uuid4_hex(),
        root_conversation_id=conv.id,
        parent_conversation_id=conv.id,
        project_id=active_agent,
        labels={PROJECT_IDENTITY_LABEL_KEY: "lead"},
        created_at=0,
        updated_at=0,
    )

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        # Plain Factory project (not an active Omni Agent) is refused on call too.
        not_agent = await provider.call(
            _conversation(project_id=plain_project), "sys_goal_list", {}
        )
        assert not_agent["isError"] is True

        # Capped to Editor: cannot create Goals (requires Manager), can still create Tasks.
        capped_goal = await provider.call(
            conv,
            "sys_goal_create",
            {"title": "Should fail under cap"},
            actor={"run_as": ALICE, LEVEL_CAP_ACTOR_KEY: str(LEVEL_EDIT)},
        )
        assert capped_goal["isError"] is True
        assert "authority cap" in capped_goal["result"]["output"]

        # Capped to Read: cannot create Tasks either.
        capped_task = await provider.call(
            conv,
            "sys_task_create",
            {"title": "Should fail under read cap"},
            actor={"run_as": ALICE, LEVEL_CAP_ACTOR_KEY: str(LEVEL_READ)},
        )
        assert capped_task["isError"] is True
        assert "authority cap" in capped_task["result"]["output"]

        # Role side chat cannot create Goals or Tasks.
        side_goal = await provider.call(side_chat, "sys_goal_create", {"title": "Side chat goal"})
        assert side_goal["isError"] is True
        side_task = await provider.call(side_chat, "sys_task_create", {"title": "Side chat task"})
        assert side_task["isError"] is True


@pytest.mark.asyncio
async def test_unmapped_task_returns_goal_hint_and_supports_retroactive_goal_link(
    tmp_path: Path,
) -> None:
    goal_store, orch_store, state_machine = _build_stores(tmp_path)
    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        session_owner=lambda _c: ALICE,
    )
    agent_id = nonsecret_uuid4_hex()
    other_agent_id = nonsecret_uuid4_hex()
    conv = _conversation(project_id=agent_id)

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        # Creating a task when the agent has no active goals surfaces a goal_hint.
        first = await provider.call(
            conv,
            "sys_task_create",
            {"title": "Investigate nightly test flake"},
            actor={"run_as": ALICE},
        )
        assert first["isError"] is False, first
        first_payload = json.loads(first["result"]["output"])
        assert first_payload["task"]["goal_id"] is None
        assert "sys_goal_create" in first_payload["goal_hint"]
        task_id = first_payload["task"]["id"]

        # Create an active goal for this agent and one for another agent.
        agent_goal = goal_store.create_goal(title="Keep nightly CI green", agent_id=agent_id)
        other_goal = goal_store.create_goal(title="Other agent goal", agent_id=other_agent_id)

        # Creating another unmapped task surfaces active_goals + link hint.
        second = await provider.call(
            conv,
            "sys_task_create",
            {"title": "Audit runner memory spikes"},
            actor={"run_as": ALICE},
        )
        assert second["isError"] is False, second
        second_payload = json.loads(second["result"]["output"])
        assert second_payload["active_goals"] == [
            {"id": agent_goal.id, "title": "Keep nightly CI green"}
        ]
        assert "sys_task_update" in second_payload["goal_hint"]

        # Retroactively link the first task to the agent's goal without changing state.
        linked = await provider.call(
            conv,
            "sys_task_update",
            {"task_id": task_id, "goal_id": agent_goal.id},
            actor={"run_as": ALICE},
        )
        assert linked["isError"] is False, linked
        linked_task = json.loads(linked["result"]["output"])["task"]
        assert linked_task["goal_id"] == agent_goal.id
        assert linked_task["lifecycle_state"] == "queued"

        # Linking to another agent's goal is rejected.
        bad_link = await provider.call(
            conv,
            "sys_task_update",
            {"task_id": task_id, "goal_id": other_goal.id},
            actor={"run_as": ALICE},
        )
        assert bad_link["isError"] is True
        assert "another agent" in bad_link["result"]["output"]

        # Calling sys_task_update with neither state nor goal_id is rejected.
        empty_update = await provider.call(
            conv,
            "sys_task_update",
            {"task_id": task_id},
            actor={"run_as": ALICE},
        )
        assert empty_update["isError"] is True


@pytest.mark.asyncio
async def test_specialist_create_and_list_tools(tmp_path: Path) -> None:
    from omnigent.omni_agents.agent_service import OmniAgentService
    from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

    goal_store, orch_store, state_machine = _build_stores(tmp_path)
    db_uri = f"sqlite:///{tmp_path / 'projects.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    agent_service = OmniAgentService(project_store)

    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        agent_service=agent_service,
        session_owner=lambda _c: ALICE,
    )
    tool_names = {t["name"] for t in provider.tools()}
    assert {"sys_specialist_list", "sys_specialist_create"}.issubset(tool_names)

    parent_id = nonsecret_uuid4_hex()
    conv = _conversation(project_id=parent_id)

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        created = await provider.call(
            conv,
            "sys_specialist_create",
            {
                "name": "Security Audit Specialist",
                "domain": "Weekly dependency and auth security audits",
                "description": "Owns recurring dependency and auth endpoint reviews.",
                "initial_goal_title": "Weekly security audit completes cleanly",
                "initial_goal_success_criteria": "Zero unowned critical findings.",
            },
            actor={"run_as": ALICE},
        )
        assert created["isError"] is False, created
        payload = json.loads(created["result"]["output"])
        spec = payload["specialist"]
        assert spec["name"] == "Security Audit Specialist"
        assert spec["parent_id"] == parent_id
        assert spec["sidebar_visible"] is True
        assert payload["initial_goal"]["title"] == "Weekly security audit completes cleanly"

        listed = await provider.call(conv, "sys_specialist_list", {}, actor={"run_as": ALICE})
        assert listed["isError"] is False, listed
        specialists = json.loads(listed["result"]["output"])["specialists"]
        assert any(
            s["id"] == spec["id"] and s["name"] == "Security Audit Specialist" for s in specialists
        )

        # Verify the seeded goal belongs to the new specialist agent.
        seeded = goal_store.list_agent_goals_page(spec["id"], status="active", limit=5)
        assert [g.title for g in seeded.goals] == ["Weekly security audit completes cleanly"]


@pytest.mark.asyncio
async def test_project_create_tool_creates_separate_project_goal_and_tasks(
    tmp_path: Path,
) -> None:
    from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

    goal_store, orch_store, state_machine = _build_stores(tmp_path)
    db_uri = f"sqlite:///{tmp_path / 'projects_separate.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    announced: list[str | None] = []

    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        project_store=project_store,
        announce_projects_changed=announced.append,
        session_owner=lambda _c: ALICE,
    )
    tool_names = {t["name"] for t in provider.tools()}
    assert "sys_project_create" in tool_names

    agent_id = nonsecret_uuid4_hex()
    conv = _conversation(project_id=agent_id)

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        res = await provider.call(
            conv,
            "sys_project_create",
            {
                "name": "Goal Analytics Dashboard",
                "description": "Multi-workstream backend, UI, and export feature.",
                "goal_title": "Ship Goal Analytics Dashboard",
                "initial_tasks": [
                    "Add analytics aggregation endpoint",
                    "Build dashboard charts and filters",
                    "Add CSV export and E2E tests",
                ],
            },
            actor={"run_as": ALICE},
        )
        assert res["isError"] is False, res
        payload = json.loads(res["result"]["output"])
        proj = payload["project"]
        assert proj["name"] == "Goal Analytics Dashboard"
        assert proj["sidebar_visible"] is True
        assert payload["goal"]["title"] == "Ship Goal Analytics Dashboard"
        assert len(payload["tasks"]) == 3
        assert all(t["project_id"] == proj["id"] for t in payload["tasks"])
        assert all(t["form_factor"] == "project" for t in payload["tasks"])
        assert all(t["goal_id"] == payload["goal"]["id"] for t in payload["tasks"])
        assert announced == [ALICE]

        # Confirm the created Project is a separate non-agent project row.
        stored = project_store.get(proj["id"], user_id=ALICE)
        assert stored is not None
        assert "omni_agent" not in (stored.config or {})

        # Empty initial_tasks is rejected.
        bad = await provider.call(
            conv,
            "sys_project_create",
            {"name": "Empty Project", "initial_tasks": []},
            actor={"run_as": ALICE},
        )
        assert bad["isError"] is True


@pytest.mark.asyncio
async def test_specialist_delegate_auto_starts_cold_thread_and_delivers_turn(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from omnigent.omni_agents.agent_service import OmniAgentService
    from omnigent.omni_agents.agent_threads import OmniAgentThreads
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
    from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

    goal_store, orch_store, state_machine = _build_stores(tmp_path)
    db_uri = f"sqlite:///{tmp_path / 'delegate.db'}"
    project_store = SqlAlchemyProjectStore(db_uri)
    conv_store = SqlAlchemyConversationStore(db_uri)
    perm_store = SqlAlchemyPermissionStore(db_uri)
    agent_service = OmniAgentService(project_store)
    agent_threads = OmniAgentThreads(conv_store, perm_store)

    host_1 = nonsecret_uuid4_hex()
    host_fallback = nonsecret_uuid4_hex()
    harness_agent_id = nonsecret_uuid4_hex()
    online_hosts = {host_1}

    class _FakeHostRegistry:
        def get(self, host_id: str) -> object | None:
            return object() if host_id in online_hosts else None

    class _FakeHostStore:
        def is_online(self, host_id: str) -> bool:
            return host_id in online_hosts

        def online_host_ids(self, host_ids: list[str]) -> set[str]:
            return {hid for hid in host_ids if hid in online_hosts}

        def list_hosts(self, _user_id: str) -> list[object]:
            return [SimpleNamespace(id=host_fallback, default_workspace="/fallback")]

    delivered_calls: list[tuple[str, Any]] = []

    class _FakeTurnDelivery:
        async def deliver(self, session_id: str, request: Any) -> bool:
            delivered_calls.append((session_id, request))
            return True

    provider = OmniWorkTools(
        goal_store=goal_store,
        orchestration_store=orch_store,
        state_machine=state_machine,
        agent_service=agent_service,
        agent_threads=agent_threads,
        conversation_store=conv_store,
        permission_store=perm_store,
        host_registry=_FakeHostRegistry(),
        host_store=_FakeHostStore(),
        turn_delivery=_FakeTurnDelivery(),
        session_owner=lambda _c: ALICE,
    )
    assert "sys_specialist_delegate" in {t["name"] for t in provider.tools()}

    with workspace_scope(DEFAULT_WORKSPACE_ID):
        coord = agent_service.create_agent(ALICE, name="Engineering Coordinator")
        specialist = agent_service.create_agent(
            ALICE,
            name="Release Readiness Auditor",
            description="Owns weekly release readiness audits.",
        )
        goal = goal_store.create_goal(
            title="Weekly release readiness",
            agent_id=specialist.id,
            owner_user_id=ALICE,
            created_by="agent",
        )
        caller_conv = conv_store.create_conversation(
            title="Coordinator Chat",
            agent_id=harness_agent_id,
            project_id=coord.id,
            host_id=host_1,
            workspace="/work/repo",
        )

        # 0. Invalid goal_id fails fast BEFORE creating a specialist thread.
        bad_goal_res = await provider.call(
            caller_conv,
            "sys_specialist_delegate",
            {
                "specialist_id": specialist.id,
                "request": "Should fail before thread creation.",
                "goal_id": nonsecret_uuid4_hex(),
            },
            actor={"run_as": ALICE},
        )
        assert bad_goal_res["isError"] is True
        assert agent_threads.get_thread(specialist.id, ALICE) is None

        # 1. Cold specialist (no live thread): auto-creates thread on host-1 and delivers.
        res = await provider.call(
            caller_conv,
            "sys_specialist_delegate",
            {
                "specialist_id": specialist.id,
                "request": "Run Friday's release readiness audit and verify rollback sign-off.",
                "title": "Friday release readiness audit",
                "goal_id": goal.id,
                "priority": "high",
            },
            actor={"run_as": ALICE},
        )
        assert res["isError"] is False, res
        payload = json.loads(res["result"]["output"])
        assert payload["delegated"] is True
        assert payload["thread_created"] is True
        assert payload["host_id"] == host_1
        assert payload["delivery_status"] == "delivering"
        assert payload["specialist"]["id"] == specialist.id
        assert payload["task"]["title"] == "Friday release readiness audit"
        assert payload["task"]["goal_id"] == goal.id
        first_thread_id = payload["thread_id"]
        assert agent_threads.get_thread(specialist.id, ALICE) == first_thread_id
        grants, _ = perm_store.list_for_session(first_thread_id, limit=10)
        assert any(g.user_id == ALICE for g in grants)
        assert len(delivered_calls) == 1
        assert delivered_calls[0][0] == first_thread_id
        assert delivered_calls[0][1].project_id == specialist.id
        assert "Friday's release readiness audit" in delivered_calls[0][1].text

        # 2. Warm specialist: reuses the existing online thread without creating another.
        res2 = await provider.call(
            caller_conv,
            "sys_specialist_delegate",
            {
                "specialist_id": specialist.id,
                "request": "Also check the changelog diff.",
            },
            actor={"run_as": ALICE},
        )
        assert res2["isError"] is False, res2
        payload2 = json.loads(res2["result"]["output"])
        assert payload2["thread_id"] == first_thread_id
        assert payload2["thread_created"] is False
        assert len(delivered_calls) == 2

        # 3. Offline host fallback: if host-1 goes offline, switches to host-fallback.
        online_hosts.clear()
        online_hosts.add(host_fallback)
        res3 = await provider.call(
            caller_conv,
            "sys_specialist_delegate",
            {
                "specialist_id": specialist.id,
                "request": "Continue on the fallback online host.",
            },
            actor={"run_as": ALICE},
        )
        assert res3["isError"] is False, res3
        payload3 = json.loads(res3["result"]["output"])
        assert payload3["host_id"] == host_fallback
        assert payload3["thread_id"] != first_thread_id
        assert payload3["thread_created"] is True

        # 4. Rejects self-delegation and unauthorized/missing specialists.
        self_res = await provider.call(
            caller_conv,
            "sys_specialist_delegate",
            {"specialist_id": coord.id, "request": "Delegate to self"},
            actor={"run_as": ALICE},
        )
        assert self_res["isError"] is True

        missing_res = await provider.call(
            caller_conv,
            "sys_specialist_delegate",
            {"specialist_id": nonsecret_uuid4_hex(), "request": "Unknown specialist"},
            actor={"run_as": ALICE},
        )
        assert missing_res["isError"] is True

        # 5. No online host returns clean error.
        online_hosts.clear()
        no_host_res = await provider.call(
            caller_conv,
            "sys_specialist_delegate",
            {"specialist_id": specialist.id, "request": "Run while offline"},
            actor={"run_as": ALICE},
        )
        assert no_host_res["isError"] is True
        assert "No online host" in no_host_res["result"]["output"]
