"""The orchestration HTTP routes over a real app, SQLite database and header auth."""

from __future__ import annotations

import dataclasses
import itertools
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from omnigent.db import OmnigentBase
from omnigent.db.omni_agents_models import (
    SqlOmniHandoff,
    SqlOmniNeedsYouItem,
    SqlOmniSystemNotice,
    SqlOmniTaskLifecycle,
)
from omnigent.errors import OmnigentError
from omnigent.omni_agents.lifecycle_graph import RESTATEMENT_ERROR
from omnigent.omni_agents.models import (
    NeedsYouItem,
    NeedsYouItemKind,
    NeedsYouStatus,
    NoticeActionKind,
    SystemNoticeKind,
    TaskLifecycleState,
)
from omnigent.omni_agents.routes import create_omni_agents_router
from omnigent.omni_agents.state_machine import TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore
from omnigent.server.auth import UnifiedAuthProvider
from omnigent.util.uuid import nonsecret_uuid4_hex

ALICE = {"X-Forwarded-Email": "alice@example.com"}
BOB = {"X-Forwarded-Email": "bob@example.com"}
PROJECT = nonsecret_uuid4_hex()
AGENT = nonsecret_uuid4_hex()
REQUESTER, WORKER, HOST = (nonsecret_uuid4_hex() for _ in range(3))
_TABLES = (SqlOmniTaskLifecycle, SqlOmniHandoff, SqlOmniSystemNotice, SqlOmniNeedsYouItem)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqlAlchemyOmniOrchestrationStore]:
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'omni.db'}")
    OmnigentBase.metadata.create_all(
        engine, tables=[cast(sa.Table, model.__table__) for model in _TABLES]
    )
    yield SqlAlchemyOmniOrchestrationStore(engine, clock=itertools.count(1_700_000_000).__next__)
    engine.dispose()


@pytest.fixture
def machine(store: SqlAlchemyOmniOrchestrationStore) -> TaskStateMachine:
    return TaskStateMachine(store)


def _app(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine, **kwargs: Any
) -> FastAPI:
    app = FastAPI()

    # Mirrors the server's handler so auth failures answer with their own status.
    @app.exception_handler(OmnigentError)
    async def _handle(_request: Request, exc: OmnigentError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content={"detail": str(exc)})

    router = create_omni_agents_router(
        store=store,
        state_machine=machine,
        auth_provider=UnifiedAuthProvider(source="header", local_single_user=False),
        **kwargs,
    )
    app.include_router(router, prefix="/v1")
    return app


@pytest.fixture
def client(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> Iterator[TestClient]:
    with TestClient(_app(store, machine)) as test_client:
        yield test_client


def _create(client: TestClient, title: str = "Ship the release", **body: Any) -> dict[str, Any]:
    body.setdefault("agent_id", AGENT)
    response = client.post(
        "/v1/factory/tasks", json={"project_id": PROJECT, "title": title, **body}, headers=ALICE
    )
    assert response.status_code == 201, response.text
    return response.json()


def _question(store: SqlAlchemyOmniOrchestrationStore, task: dict[str, Any]) -> NeedsYouItem:
    return store.create_or_update_needs_you_item(
        NeedsYouItem(
            id=nonsecret_uuid4_hex(),
            owner_user_id=task["owner_user_id"],
            item_kind=NeedsYouItemKind.QUESTION,
            status=NeedsYouStatus.OPEN,
            title="Which branch?",
            body="Pick the base branch.",
            created_at=1,
            updated_at=1,
            agent_id=task["agent_id"],
            task_id=task["id"],
        )
    )


def test_requests_without_identity_are_rejected(client: TestClient) -> None:
    assert client.get("/v1/factory/tasks").status_code == 401


def test_task_crud_and_transitions(client: TestClient) -> None:
    goal = nonsecret_uuid4_hex()
    task = _create(client, goal_id=goal, priority="high", requester_session_id=REQUESTER)
    assert task["state"] == "queued"
    assert task["owner_user_id"] == "alice@example.com"

    listed = client.get("/v1/factory/tasks", params={"goal_id": goal}, headers=ALICE).json()
    assert [t["id"] for t in listed["tasks"]] == [task["id"]]
    assert listed["total_count"] == 1
    assert listed["next_cursor"] is None

    moved = client.post(
        f"/v1/factory/tasks/{task['id']}/dispatch-plain",
        json={"worker_session_id": WORKER},
        headers=ALICE,
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["task"]["state"] == "running"
    assert moved.json()["task"]["worker_session_id"] == WORKER
    assert moved.json()["progress_card"]["requester_session_id"] == REQUESTER

    done = client.patch(
        f"/v1/factory/tasks/{task['id']}",
        json={"state": "done", "change_summary": "Shipped", "result_summary": "v1.2"},
        headers=ALICE,
    ).json()
    assert done["task"]["state"] == "done"
    assert done["task"]["result_summary"] == "v1.2"

    invalid = client.patch(
        f"/v1/factory/tasks/{task['id']}",
        json={"state": "running", "change_summary": "Again"},
        headers=ALICE,
    )
    assert invalid.status_code == 409

    fetched = client.get(f"/v1/factory/tasks/{task['id']}", headers=ALICE).json()
    assert fetched["task"]["state"] == "done"
    assert fetched["handoffs"] == []
    assert fetched["needs_you"] == []


def test_list_filters_states_and_rejects_bad_input(client: TestClient) -> None:
    queued = _create(client, "Write docs")
    running = _create(client, "Fix the build", priority="urgent")
    client.patch(
        f"/v1/factory/tasks/{running['id']}",
        json={"state": "running", "change_summary": "Go"},
        headers=ALICE,
    )

    def ids(**params: Any) -> set[str]:
        response = client.get("/v1/factory/tasks", params=params, headers=ALICE)
        assert response.status_code == 200, response.text
        return {t["id"] for t in response.json()["tasks"]}

    assert ids(state="running") == {running["id"]}
    assert ids(state="queued,running") == {queued["id"], running["id"]}
    assert ids(state=["queued", "running"]) == {queued["id"], running["id"]}
    assert ids(priority="urgent") == {running["id"]}
    assert ids(q="docs") == {queued["id"]}
    assert ids(agent_id=AGENT) == {queued["id"], running["id"]}

    page = client.get("/v1/factory/tasks", params={"limit": 1}, headers=ALICE).json()
    assert len(page["tasks"]) == 1 and page["next_cursor"]
    rest = client.get(
        "/v1/factory/tasks", params={"limit": 1, "cursor": page["next_cursor"]}, headers=ALICE
    ).json()
    assert {page["tasks"][0]["id"], rest["tasks"][0]["id"]} == {queued["id"], running["id"]}

    def status(**params: Any) -> int:
        return client.get("/v1/factory/tasks", params=params, headers=ALICE).status_code

    assert status(cursor="garbage") == 400
    assert status(state="sleeping") == 422
    assert status(priority="meh") == 422
    assert status(limit=0) == 422
    assert status(limit=201) == 422
    assert status(goal_id="not-a-uuid") == 422
    assert client.get("/v1/factory/tasks/not-a-uuid", headers=ALICE).status_code == 404


def test_create_validates_a_child_on_its_typed_step_not_its_title(client: TestClient) -> None:
    parent = _create(client, "Migrate the billing service")

    def post_child(title: str, step: dict[str, Any] | None) -> Any:
        body: dict[str, Any] = {
            "agent_id": AGENT,
            "project_id": PROJECT,
            "title": title,
            "parent_task_id": parent["id"],
        }
        if step is not None:
            body["step"] = step
        return client.post("/v1/factory/tasks", json=body, headers=ALICE)

    # A near-copy of the parent's title is fine when the step is declared distinct.
    first = post_child("Migrate billing service", {"step_key": "backup", "planned_step_count": 3})
    assert first.status_code == 201, first.text
    assert first.json()["step_key"] == "backup"

    # Distinct wording does not rescue a duplicate key or a missing declaration.
    duplicate = post_child("Back up the ledger tables", {"step_key": "backup"})
    assert duplicate.status_code == 422
    assert "Duplicate sub-task step_key" in duplicate.json()["detail"]
    missing = post_child("Back up the ledger tables", None)
    assert missing.status_code == 422
    assert "step metadata" in missing.json()["detail"]

    # A malformed step is refused by the schema before it reaches the state machine.
    assert post_child("Cut over", {"step_key": "Cut Over"}).status_code == 422
    assert post_child("Cut over", {"step_key": "cutover", "role": "restates"}).status_code == 422

    second = post_child("Cut over traffic", {"step_key": "cutover"})
    assert second.status_code == 201, second.text


def test_create_rejects_a_lone_one_step_plan_whatever_its_title(client: TestClient) -> None:
    parent = _create(client, "Migrate the billing service")
    response = client.post(
        "/v1/factory/tasks",
        json={
            "agent_id": AGENT,
            "project_id": PROJECT,
            "title": "Write a rollback runbook for the ledger",
            "parent_task_id": parent["id"],
            "step": {"step_key": "runbook", "planned_step_count": 1},
        },
        headers=ALICE,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == RESTATEMENT_ERROR


def test_create_rejects_bad_enums(client: TestClient) -> None:
    body = {"agent_id": AGENT, "project_id": PROJECT, "title": "t", "priority": "meh"}
    assert client.post("/v1/factory/tasks", json=body, headers=ALICE).status_code == 422


def test_handoff_lifecycle_reports_back_to_the_source(client: TestClient) -> None:
    task = _create(client)
    client.patch(
        f"/v1/factory/tasks/{task['id']}",
        json={"state": "running", "change_summary": "Go"},
        headers=ALICE,
    )
    target = nonsecret_uuid4_hex()
    created = client.post(
        f"/v1/factory/tasks/{task['id']}/handoffs",
        json={"target_agent_id": target},
        headers=ALICE,
    )
    assert created.status_code == 201, created.text
    handoff = created.json()["handoff"]
    assert handoff["state"] == "dispatched"
    assert created.json()["progress_card"]["state"] == "waiting_on_dependency"

    detail = client.get(f"/v1/factory/tasks/{task['id']}", headers=ALICE).json()
    assert [h["id"] for h in detail["handoffs"]] == [handoff["id"]]

    finished = client.patch(
        f"/v1/factory/handoffs/{handoff['id']}",
        json={"state": "completed", "result_summary": "Reviewed"},
        headers=ALICE,
    )
    assert finished.status_code == 200, finished.text
    assert finished.json()["handoff"]["state"] == "completed"
    assert finished.json()["progress_card"]["state"] == "running"

    again = client.patch(
        f"/v1/factory/handoffs/{handoff['id']}", json={"state": "running"}, headers=ALICE
    )
    assert again.status_code == 409
    assert (
        client.patch(
            f"/v1/factory/handoffs/{handoff['id']}", json={"state": "running"}, headers=BOB
        ).status_code
        == 404
    )


def test_dispatch_plain_without_a_dispatcher_starts_the_task(client: TestClient) -> None:
    task = _create(client, "Rotate the keys")
    response = client.post(
        f"/v1/factory/tasks/{task['id']}/dispatch-plain",
        json={"worker_session_id": WORKER, "host_id": HOST},
        headers=ALICE,
    )
    assert response.status_code == 200, response.text
    moved = response.json()["task"]
    assert (moved["state"], moved["worker_session_id"], moved["host_id"]) == (
        "running",
        WORKER,
        HOST,
    )
    assert moved["change_summary"] == "Started: Rotate the keys"


def test_dispatch_plain_delegates_to_the_dispatcher(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class RecordingDispatcher:
        def dispatch(self, task_id: str, **kwargs: Any) -> Any:
            calls.append((task_id, kwargs))
            return machine.transition_task(
                task_id, TaskLifecycleState.RUNNING, change_summary="Dispatched"
            )

    with TestClient(_app(store, machine, plain_dispatcher=RecordingDispatcher())) as client:
        task = _create(client)
        response = client.post(f"/v1/factory/tasks/{task['id']}/dispatch-plain", headers=ALICE)
        assert response.status_code == 200, response.text
        assert response.json()["task"]["change_summary"] == "Dispatched"
        assert (
            client.post(f"/v1/factory/tasks/{task['id']}/dispatch-plain", headers=BOB).status_code
            == 404
        )
    assert calls == [
        (
            task["id"],
            {"owner_user_id": "alice@example.com", "worker_session_id": None, "host_id": None},
        )
    ]


def test_owner_isolation(
    client: TestClient, store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    task = _create(client)
    item = _question(store, task)
    machine.record_systemic_blocker(
        "alice@example.com",
        SystemNoticeKind.AUTH_EXPIRED,
        "auth:alice",
        "Sign in again",
        "Your token expired.",
        [task["id"]],
    )
    notice = client.get("/v1/system-notices", headers=ALICE).json()["notices"][0]

    tid, iid, nid = task["id"], item.id, notice["id"]
    assert client.get(f"/v1/factory/tasks/{tid}", headers=BOB).status_code == 404
    assert (
        client.patch(
            f"/v1/factory/tasks/{tid}",
            json={"state": "canceled", "change_summary": "x"},
            headers=BOB,
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/factory/tasks/{tid}/handoffs", json={"target_agent_id": AGENT}, headers=BOB
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/v1/factory/tasks",
            json={
                "agent_id": AGENT,
                "project_id": PROJECT,
                "title": "Other",
                "parent_task_id": tid,
            },
            headers=BOB,
        ).status_code
        == 404
    )
    assert (
        client.post(f"/v1/needs-you/{iid}/answer", json={"text": "main"}, headers=BOB).status_code
        == 404
    )
    assert client.post(f"/v1/system-notices/{nid}/dismiss", headers=BOB).status_code == 404
    bulk = client.post(
        "/v1/needs-you/bulk-unblock", json={"group_key": "auth:alice"}, headers=BOB
    ).json()
    assert bulk["resumed_task_ids"] == [] and bulk["resolved_notice_ids"] == []

    assert client.get("/v1/factory/tasks", headers=BOB).json()["tasks"] == []
    assert (
        client.get("/v1/factory/tasks", params={"agent_id": AGENT}, headers=BOB).json()["tasks"]
        == []
    )
    bob_feed = client.get("/v1/needs-you", headers=BOB).json()
    assert bob_feed["items"] == [] and bob_feed["systemic_banners"] == []
    assert bob_feed["open_count"] == 0
    assert client.get("/v1/system-notices", headers=BOB).json()["notices"] == []

    # Alice's records are untouched by Bob's attempts.
    assert store.get_needs_you_item(iid).status == NeedsYouStatus.OPEN  # type: ignore[union-attr]
    assert client.get(f"/v1/factory/tasks/{tid}", headers=ALICE).json()["task"]["state"] == (
        "paused_budget"
    )
    dismissed = client.post(f"/v1/system-notices/{nid}/dismiss", headers=ALICE).json()
    assert dismissed["notice"]["status"] == "dismissed"


def test_answer_resumes_a_task_waiting_on_the_user(
    client: TestClient, store: SqlAlchemyOmniOrchestrationStore
) -> None:
    task = _create(client, requester_session_id=REQUESTER)
    for state in ("running", "waiting_on_user"):
        client.patch(
            f"/v1/factory/tasks/{task['id']}",
            json={"state": state, "change_summary": state},
            headers=ALICE,
        )
    first, second = _question(store, task), _question(store, task)
    detail = client.get(f"/v1/factory/tasks/{task['id']}", headers=ALICE).json()
    assert {i["id"] for i in detail["needs_you"]} == {first.id, second.id}

    partial = client.post(
        f"/v1/needs-you/{first.id}/answer", json={"text": "main"}, headers=ALICE
    ).json()
    assert partial["item"]["status"] == "answered"
    assert partial["item"]["answer"] == {"text": "main"}
    assert partial["task"]["state"] == "waiting_on_user"
    assert partial["progress_card"] is None

    final = client.post(
        f"/v1/needs-you/{second.id}/answer", json={"answer": {"choice": "b"}}, headers=ALICE
    ).json()
    assert final["task"]["state"] == "running"
    assert final["progress_card"]["state"] == "running"
    assert client.get("/v1/needs-you", headers=ALICE).json()["items"] == []
    assert (
        client.post(f"/v1/needs-you/{second.id}/answer", json={}, headers=ALICE).status_code == 422
    )


def test_budget_pause_collapses_into_one_banner_and_bulk_unblock_resumes_all(
    client: TestClient, machine: TaskStateMachine
) -> None:
    tasks = [_create(client, f"Task {n}") for n in range(57)]
    machine.record_systemic_blocker(
        "alice@example.com",
        SystemNoticeKind.BUDGET_EXHAUSTED,
        "budget:alice",
        "Budget exhausted",
        "Raise the budget to continue.",
        [task["id"] for task in tasks],
    )
    feed = client.get("/v1/needs-you", headers=ALICE).json()
    assert feed["items"] == []
    assert len(feed["systemic_banners"]) == 1
    banner = feed["systemic_banners"][0]
    assert banner["affected_count"] == 57
    assert banner["notice_kind"] == "budget_exhausted"
    assert feed["open_count"] == 1
    paused = client.get(
        "/v1/factory/tasks", params={"state": "paused_budget", "limit": 200}, headers=ALICE
    ).json()
    assert len(paused["tasks"]) == 57

    result = client.post(
        "/v1/needs-you/bulk-unblock", json={"group_key": "budget:alice"}, headers=ALICE
    )
    assert result.status_code == 200, result.text
    body = result.json()
    assert sorted(body["resumed_task_ids"]) == sorted(task["id"] for task in tasks)
    assert len(body["resolved_notice_ids"]) == 1
    assert body["cleared_item_ids"] == banner["item_ids"]

    queued = client.get(
        "/v1/factory/tasks", params={"state": "queued", "limit": 200}, headers=ALICE
    ).json()
    assert len(queued["tasks"]) == 57
    assert client.get("/v1/needs-you", headers=ALICE).json()["systemic_banners"] == []
    assert client.get("/v1/system-notices", headers=ALICE).json()["notices"] == []


def test_auth_expired_banner_exposes_in_app_sign_in_action_on_needs_you_route(
    client: TestClient, machine: TaskStateMachine
) -> None:
    task = _create(client, "Refresh report")
    machine.record_systemic_blocker(
        "alice@example.com",
        SystemNoticeKind.AUTH_EXPIRED,
        "auth:alice",
        "Sign-in required to continue",
        (
            "Sign-in or service access expired. Sign in through Settings "
            "(/settings/integrations or /settings/mcp), then retry these tasks."
        ),
        [task["id"]],
        action_kind=NoticeActionKind.REAUTHENTICATE,
    )
    feed = client.get("/v1/needs-you", headers=ALICE).json()
    assert len(feed["systemic_banners"]) == 1
    banner = feed["systemic_banners"][0]
    assert banner["group_key"] == "auth:alice"
    assert banner["notice_kind"] == "auth_expired"
    assert banner["action_kind"] == "reauthenticate"
    assert banner["action_label"] == "Sign in"
    assert banner["action_url"] == "/settings/integrations"
    assert "/settings/integrations" in banner["message"]


def test_task_list_reads_stay_under_one_second_at_scale(
    client: TestClient, machine: TaskStateMachine
) -> None:
    agents = [nonsecret_uuid4_hex() for _ in range(50)]
    goal = nonsecret_uuid4_hex()
    for n in range(500):
        machine.create_task(
            owner_user_id="alice@example.com",
            agent_id=agents[n % 50],
            project_id=PROJECT,
            title=f"Task {n}",
            goal_id=goal if n % 10 == 0 else None,
        )
    client.get("/v1/factory/tasks", headers=ALICE)  # warm the app and connection pool

    for params, expected in (
        ({"limit": 200}, 200),
        ({"goal_id": goal, "limit": 200}, 50),
        ({"agent_id": agents[0], "limit": 200}, 10),
    ):
        started = time.perf_counter()
        response = client.get("/v1/factory/tasks", params=params, headers=ALICE)
        elapsed = time.perf_counter() - started
        assert response.status_code == 200
        assert len(response.json()["tasks"]) == expected
        assert elapsed < 1.0, f"{params} took {elapsed:.3f}s"


# --- Feature gate, session ownership, prompt answers and feed pagination -----


def test_every_route_answers_404_while_the_feature_is_off_for_the_caller(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    asked: list[str] = []

    def enabled_for(user_id: str) -> bool:
        asked.append(user_id)
        return user_id != "bob@example.com"

    with TestClient(_app(store, machine, enabled_for=enabled_for)) as client:
        task = _create(client)
        for path in ("/v1/factory/tasks", "/v1/needs-you", "/v1/system-notices"):
            assert client.get(path, headers=ALICE).status_code == 200
            assert client.get(path, headers=BOB).status_code == 404
        body = {"agent_id": AGENT, "project_id": PROJECT, "title": "Other"}
        assert client.post("/v1/factory/tasks", json=body, headers=BOB).status_code == 404
        assert client.get(f"/v1/factory/tasks/{task['id']}", headers=BOB).status_code == 404
    assert "alice@example.com" in asked and "bob@example.com" in asked


def test_sessions_owned_by_another_user_cannot_be_named(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    owners = {REQUESTER: "alice@example.com", WORKER: "bob@example.com"}
    with TestClient(_app(store, machine, session_owner=owners.get)) as client:
        task = _create(client, requester_session_id=REQUESTER)
        hijack = {"agent_id": AGENT, "project_id": PROJECT, "title": "Steal"}
        for session_id in (WORKER, nonsecret_uuid4_hex()):
            response = client.post(
                "/v1/factory/tasks",
                json={**hijack, "requester_session_id": session_id},
                headers=ALICE,
            )
            assert response.status_code == 404
        dispatch = f"/v1/factory/tasks/{task['id']}/dispatch-plain"
        assert (
            client.post(dispatch, json={"worker_session_id": WORKER}, headers=ALICE).status_code
            == 404
        )
        # A PATCH cannot bind any worker session or host.
        for field, value in (("worker_session_id", WORKER), ("host_id", HOST)):
            patched = client.patch(
                f"/v1/factory/tasks/{task['id']}",
                json={"state": "running", "change_summary": "Go", field: value},
                headers=ALICE,
            )
            assert patched.status_code == 422
        current = client.get(f"/v1/factory/tasks/{task['id']}", headers=ALICE).json()["task"]
        assert (current["state"], current["worker_session_id"]) == ("queued", None)

        owners[WORKER] = "alice@example.com"
        started = client.post(dispatch, json={"worker_session_id": WORKER}, headers=ALICE)
        assert started.status_code == 200, started.text
        assert started.json()["task"]["worker_session_id"] == WORKER


def test_a_budget_pause_requires_a_group_key(client: TestClient) -> None:
    task = _create(client)
    path = f"/v1/factory/tasks/{task['id']}"
    for key in (None, "", "   "):
        body = {"state": "paused_budget", "change_summary": "Out of budget"}
        if key is not None:
            body["blocker_group_key"] = key
        assert client.patch(path, json=body, headers=ALICE).status_code == 422
    paused = client.patch(
        path,
        json={
            "state": "paused_budget",
            "change_summary": "Out of budget",
            "blocker_group_key": "budget:alice",
        },
        headers=ALICE,
    )
    assert paused.status_code == 200, paused.text
    assert paused.json()["task"]["state"] == "paused_budget"


def test_an_answer_reaches_the_waiting_prompt(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    delivered: list[tuple[str, str | None, dict[str, Any]]] = []

    def sink(session_id: str, prompt_ref: str | None, answer: dict[str, Any]) -> None:
        delivered.append((session_id, prompt_ref, answer))

    with TestClient(_app(store, machine, prompt_answer_sink=sink)) as client:
        task = _create(client)
        prompted = store.create_or_update_needs_you_item(
            dataclasses.replace(_question(store, task), session_id=WORKER, prompt_ref="prompt-1")
        )
        unbound = _question(store, task)
        answered = client.post(
            f"/v1/needs-you/{prompted.id}/answer", json={"text": "main"}, headers=ALICE
        )
        assert answered.status_code == 200, answered.text
        assert (
            client.post(
                f"/v1/needs-you/{unbound.id}/answer", json={"text": "dev"}, headers=ALICE
            ).status_code
            == 200
        )
    # An item with no session has no prompt to deliver to.
    assert delivered == [(WORKER, "prompt-1", {"text": "main"})]


def test_queued_and_paused_tasks_reconcile_list_detail_and_allow_mark_done(
    client: TestClient,
) -> None:
    queued_task = _create(client, title="Queued after unblock")
    paused_task = _create(client, title="Paused on budget")

    paused_res = client.patch(
        f"/v1/factory/tasks/{paused_task['id']}",
        json={
            "state": "paused_budget",
            "change_summary": "Limit reached",
            "blocker_group_key": "budget:agent:test",
        },
        headers=ALICE,
    )
    assert paused_res.status_code == 200

    # List and detail both report started=False for queued tasks and paused="budget" for paused.
    list_res = client.get("/v1/factory/tasks", headers=ALICE)
    assert list_res.status_code == 200
    by_id = {row["id"]: row for row in list_res.json()["tasks"]}
    assert by_id[queued_task["id"]]["started"] is False
    assert by_id[queued_task["id"]]["paused"] is None
    assert by_id[queued_task["id"]]["stage"]["name"] == "Queued"
    assert by_id[paused_task["id"]]["started"] is True
    assert by_id[paused_task["id"]]["paused"] == "budget"

    detail_res = client.get(f"/v1/factory/tasks/{queued_task['id']}", headers=ALICE)
    assert detail_res.status_code == 200
    assert detail_res.json()["task"]["started"] is False
    assert detail_res.json()["task"]["stage"]["name"] == "Queued"

    # Explicit Mark done succeeds from both queued and paused_budget states.
    for task_id in (queued_task["id"], paused_task["id"]):
        done_res = client.patch(
            f"/v1/factory/tasks/{task_id}",
            json={"state": "done", "change_summary": "Marked done"},
            headers=ALICE,
        )
        assert done_res.status_code == 200, done_res.text
        assert done_res.json()["task"]["state"] == "done"

        detail_done = client.get(f"/v1/factory/tasks/{task_id}", headers=ALICE)
        assert detail_done.status_code == 200
        assert detail_done.json()["task"]["lifecycle_state"] == "done"
        assert detail_done.json()["task"]["stage"]["name"] == "Done"
        assert detail_done.json()["task"]["stage"]["is_complete"] is True


def test_needs_you_and_notices_page_with_a_cursor(
    client: TestClient, store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    task = _create(client)
    items = {_question(store, task).id for _ in range(3)}
    for n in range(3):
        machine.record_systemic_blocker(
            "alice@example.com",
            SystemNoticeKind.AUTH_EXPIRED,
            f"auth:{n}",
            "Sign in again",
            "Your token expired.",
            [],
        )

    def pages(path: str, key: str) -> list[list[str]]:
        seen: list[list[str]] = []
        cursor: str | None = None
        while True:
            params: dict[str, Any] = {"limit": 2}
            if cursor is not None:
                params["cursor"] = cursor
            response = client.get(path, params=params, headers=ALICE)
            assert response.status_code == 200, response.text
            seen.append([entry["id"] for entry in response.json()[key]])
            cursor = response.json()["next_cursor"]
            if cursor is None:
                return seen

    item_pages = pages("/v1/needs-you", "items")
    assert len(item_pages) >= 2 and {i for page in item_pages for i in page} == items
    notice_pages = pages("/v1/system-notices", "notices")
    assert len(notice_pages) >= 2 and sum(len(page) for page in notice_pages) == 3

    for path in ("/v1/needs-you", "/v1/system-notices"):
        assert client.get(path, params={"cursor": "garbage"}, headers=ALICE).status_code == 400
        assert client.get(path, params={"cursor": "x" * 129}, headers=ALICE).status_code == 422
        assert client.get(path, params={"limit": 0}, headers=ALICE).status_code == 422


def test_needs_you_suppresses_zero_paused_systemic_banners(
    client: TestClient, machine: TaskStateMachine
) -> None:
    paused_task = _create(client)
    machine.record_systemic_blocker(
        "alice@example.com",
        SystemNoticeKind.BUDGET_EXHAUSTED,
        "budget:agent:empty",
        "Monthly spend limit reached",
        "Zero tasks paused for this agent.",
        [],
    )
    machine.record_systemic_blocker(
        "alice@example.com",
        SystemNoticeKind.BUDGET_EXHAUSTED,
        "budget:agent:active",
        "Monthly spend limit reached",
        "One task paused for this agent.",
        [paused_task["id"]],
    )

    feed = client.get("/v1/needs-you", headers=ALICE).json()
    assert len(feed["systemic_banners"]) == 1
    assert feed["systemic_banners"][0]["group_key"] == "budget:agent:active"
    assert feed["systemic_banners"][0]["affected_count"] == 1
    assert feed["open_count"] == 1


def test_needs_you_excludes_deleted_agent_banners_and_items(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    deleted_agent = "a" * 32
    active_agents = {AGENT}

    with TestClient(_app(store, machine, active_agent_ids=lambda _owner: active_agents)) as client:
        active_task = _create(client, title="Active task", agent_id=AGENT)
        deleted_task = _create(client, title="Deleted agent task", agent_id=deleted_agent)

        machine.record_systemic_blocker(
            "alice@example.com",
            SystemNoticeKind.BUDGET_EXHAUSTED,
            f"budget:agent:{AGENT}",
            "Monthly spend limit reached",
            "Active agent hit limit.",
            [active_task["id"]],
            agent_id=AGENT,
        )
        machine.record_systemic_blocker(
            "alice@example.com",
            SystemNoticeKind.BUDGET_EXHAUSTED,
            f"budget:agent:{deleted_agent}",
            "Monthly spend limit reached",
            "Deleted agent hit limit.",
            [deleted_task["id"]],
            agent_id=deleted_agent,
        )

        feed = client.get("/v1/needs-you", headers=ALICE).json()
        assert [b["group_key"] for b in feed["systemic_banners"]] == [f"budget:agent:{AGENT}"]
        assert feed["systemic_banners"][0]["affected_task_ids"] == [active_task["id"]]
        assert feed["open_count"] == 1


def test_list_tasks_excludes_deleted_agent_tasks(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    deleted_agent = "a" * 32
    active_agents = {AGENT}

    with TestClient(_app(store, machine, active_agent_ids=lambda _owner: active_agents)) as client:
        active_task = _create(client, title="Active task", agent_id=AGENT)
        _create(client, title="Deleted agent task", agent_id=deleted_agent)

        listing = client.get("/v1/factory/tasks", headers=ALICE).json()
        assert [t["id"] for t in listing["tasks"]] == [active_task["id"]]
        assert listing["total_count"] == 1

        deleted_listing = client.get(
            f"/v1/factory/tasks?agent_id={deleted_agent}", headers=ALICE
        ).json()
        assert deleted_listing["tasks"] == []
        assert deleted_listing["total_count"] == 0

        active_agents.clear()
        empty_listing = client.get("/v1/factory/tasks", headers=ALICE).json()
        assert empty_listing["tasks"] == []
        assert empty_listing["total_count"] == 0
