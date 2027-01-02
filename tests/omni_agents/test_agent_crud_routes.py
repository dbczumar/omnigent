"""Server integration tests for the ``/v1/omni-agents`` CRUD and thread routes."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.omni_agents.models import TaskLifecycleState
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.auth import LEVEL_OWNER, AuthProvider
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore


class _HeaderAuthProvider(AuthProvider):
    """Test auth provider that resolves the caller from ``X-Test-User``."""

    def __init__(self, default_user: str = "alice@example.com") -> None:
        self._default_user = default_user

    def get_user_id(self, request) -> str | None:
        return request.headers.get("x-test-user", self._default_user)


def _make_client(
    tmp_path: Path, *, multi_user: bool = False
) -> tuple[TestClient, FastAPI, SqlAlchemyConversationStore]:
    db_uri = f"sqlite:///{tmp_path / 'omni_agents_crud.db'}"
    agent_store = SqlAlchemyAgentStore(db_uri)
    default_agent_id = uuid.uuid4().hex
    agent_store.create(
        agent_id=default_agent_id,
        name="claude-native",
        bundle_location=f"{default_agent_id}/bundle.tar.gz",
    )
    project_store = SqlAlchemyProjectStore(db_uri)
    conversation_store = SqlAlchemyConversationStore(db_uri)
    permission_store = SqlAlchemyPermissionStore(db_uri) if multi_user else None
    auth_provider = _HeaderAuthProvider() if multi_user else None
    artifacts = LocalArtifactStore(str(tmp_path / "artifacts"))
    app = create_app(
        agent_store=agent_store,
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=conversation_store,
        artifact_store=artifacts,
        agent_cache=AgentCache(artifact_store=artifacts, cache_dir=tmp_path / "cache"),
        project_store=project_store,
        permission_store=permission_store,
        auth_provider=auth_provider,
    )
    return TestClient(app), app, conversation_store


def test_list_provisions_builtin_omni_and_composer_create_flow(tmp_path: Path) -> None:
    """Mimics ``NewAgentLandingView.tsx``: list Omni, create unnamed agent, bind real session."""
    client, _app, conv_store = _make_client(tmp_path)

    listed = client.get("/v1/omni-agents")
    assert listed.status_code == 200
    data = listed.json()["data"]
    assert len(data) == 1
    omni = data[0]
    assert omni["object"] == "omni_agent"
    assert omni["builtin"] == "omni"
    assert omni["icon"] == "starfish"
    assert omni["id"] == omni["project_id"]

    # Zero-form composer creation sends only instructions (no name).
    created_res = client.post(
        "/v1/omni-agents",
        json={"instructions": "Watch my PR queue and follow up on stale reviews."},
    )
    assert created_res.status_code == 200
    created = created_res.json()
    assert created["object"] == "omni_agent"
    assert created["name"] == "New agent"
    assert created["unnamed"] is True
    assert created["instructions"] == "Watch my PR queue and follow up on stale reviews."
    assert created["icon"] != "starfish"

    # Second unnamed agent gets a non-colliding placeholder name.
    second_res = client.post("/v1/omni-agents", json={"instructions": "Track weekly KPIs."})
    assert second_res.status_code == 200
    assert second_res.json()["name"] == "New agent 2"

    # Thread endpoint does not manufacture a hostless zombie conversation before session creation.
    thread_res = client.get(f"/v1/omni-agents/{created['id']}/thread")
    assert thread_res.status_code == 200
    assert thread_res.json() == {"agent_id": created["id"], "conversation_id": None}

    # Once the client starts a real session in the agent's project and claims it, GET /thread
    # stably returns that exact session id on every reselect.
    live_session = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=created["id"],
        title=created["name"],
        host_id=uuid.uuid4().hex,
        workspace="/home/user",
    )
    claim_res = client.put(
        f"/v1/omni-agents/{created['id']}/thread",
        json={"conversation_id": live_session.id},
    )
    assert claim_res.status_code == 200
    assert claim_res.json() == {
        "agent_id": created["id"],
        "conversation_id": live_session.id,
        "claimed": True,
    }
    assert client.get(f"/v1/omni-agents/{created['id']}/thread").json() == {
        "agent_id": created["id"],
        "conversation_id": live_session.id,
    }

    # Newly created agents appear in the list after Omni.
    listed_after = client.get("/v1/omni-agents").json()["data"]
    assert [agent["id"] for agent in listed_after] == [
        omni["id"],
        created["id"],
        second_res.json()["id"],
    ]


def test_warm_lifecycle_update_order_and_soft_delete_restore_purge(tmp_path: Path) -> None:
    client, _app, _conv = _make_client(tmp_path)

    # Warm agent is hidden from list until claimed, or removed on discard.
    warm_a = client.post("/v1/omni-agents", json={"warm": True}).json()
    warm_b = client.post("/v1/omni-agents", json={"warm": True}).json()
    assert warm_a["warm"] is True
    listed_ids = [a["id"] for a in client.get("/v1/omni-agents").json()["data"]]
    assert warm_a["id"] not in listed_ids
    assert warm_b["id"] not in listed_ids

    claimed = client.post(f"/v1/omni-agents/{warm_a['id']}/claim-warm")
    assert claimed.status_code == 200
    assert claimed.json()["warm"] is False
    assert client.post(f"/v1/omni-agents/{warm_b['id']}/discard-warm").status_code == 204
    assert client.get(f"/v1/omni-agents/{warm_b['id']}").status_code == 404

    # Create a second active agent and test PATCH + ordering.
    named = client.post(
        "/v1/omni-agents",
        json={"name": "Release Steward", "description": "Owns weekly releases", "icon": "orbit"},
    ).json()
    assert named["icon"] == "orbit"
    assert named["unnamed"] is False

    patched = client.patch(
        f"/v1/omni-agents/{warm_a['id']}",
        json={
            "name": "PR Reviewer",
            "description": "Reviews team PRs",
            "monthly_limit_micros": 50_000_000,
            "model": "claude-opus-5-5",
            "effort": "medium",
        },
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["name"] == "PR Reviewer"
    assert body["unnamed"] is False
    assert body["monthly_limit_micros"] == 50_000_000
    assert body["model"] == "claude-opus-5-5"

    # Explicit null clears monthly_limit_micros.
    cleared = client.patch(
        f"/v1/omni-agents/{warm_a['id']}",
        json={"monthly_limit_micros": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["monthly_limit_micros"] is None

    # Save custom sidebar order (Release Steward before PR Reviewer; Omni stays first).
    order_res = client.put(
        "/v1/omni-agents/order",
        json={"ordered_agent_ids": [named["id"], warm_a["id"]]},
    )
    assert order_res.status_code == 204
    ordered = client.get("/v1/omni-agents").json()["data"]
    assert ordered[0]["builtin"] == "omni"
    assert [a["id"] for a in ordered[1:]] == [named["id"], warm_a["id"]]

    # Soft delete -> listed in /deleted -> restore -> purge.
    deleted = client.delete(f"/v1/omni-agents/{warm_a['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted_at"] is not None
    assert client.get(f"/v1/omni-agents/{warm_a['id']}").status_code == 404
    deleted_list = client.get("/v1/omni-agents/deleted").json()["data"]
    assert [a["id"] for a in deleted_list] == [warm_a["id"]]

    restored = client.post(f"/v1/omni-agents/{warm_a['id']}/restore")
    assert restored.status_code == 200
    assert restored.json()["deleted_at"] is None
    assert client.get(f"/v1/omni-agents/{warm_a['id']}").status_code == 200

    assert client.post(f"/v1/omni-agents/{warm_a['id']}/purge").status_code == 204
    assert client.get(f"/v1/omni-agents/{warm_a['id']}").status_code == 404

    # Built-in Omni cannot be deleted or renamed.
    omni_id = ordered[0]["id"]
    assert client.delete(f"/v1/omni-agents/{omni_id}").status_code == 400
    assert client.patch(f"/v1/omni-agents/{omni_id}", json={"name": "Not Omni"}).status_code == 400


def test_thread_and_task_chat_claim_deduplication_and_working_feed(tmp_path: Path) -> None:
    client, app, conv_store = _make_client(tmp_path)
    # Warm agents do not pre-create a thread, allowing explicit claim-thread deduplication.
    agent = client.post("/v1/omni-agents", json={"warm": True}).json()
    agent_id = agent["id"]
    assert client.get(f"/v1/omni-agents/{agent_id}/thread?peek=true").json() == {
        "agent_id": agent_id,
        "conversation_id": None,
    }

    c1 = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Ops thread 1",
        host_id=uuid.uuid4().hex,
        workspace="/home/user",
    )
    c2 = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Ops thread 2",
        host_id=uuid.uuid4().hex,
        workspace="/home/user",
    )

    first_claim = client.put(
        f"/v1/omni-agents/{agent_id}/thread",
        json={"conversation_id": c1.id},
    )
    assert first_claim.status_code == 200
    assert first_claim.json() == {"agent_id": agent_id, "conversation_id": c1.id, "claimed": True}

    # Second concurrent claim converges on c1 and archives c2.
    second_claim = client.put(
        f"/v1/omni-agents/{agent_id}/thread",
        json={"conversation_id": c2.id},
    )
    assert second_claim.status_code == 200
    assert second_claim.json() == {
        "agent_id": agent_id,
        "conversation_id": c1.id,
        "claimed": False,
    }
    c2_after = conv_store.get_conversation(c2.id)
    assert c2_after is not None and c2_after.archived is True

    # Manually started unlabeled conversation in an agent project is adopted on GET /thread.
    warm_manual = client.post("/v1/omni-agents", json={"warm": True}).json()
    manual_conv = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=warm_manual["id"],
        title="Manual conversation",
        host_id=uuid.uuid4().hex,
        workspace="/home/user",
    )
    adopted = client.get(f"/v1/omni-agents/{warm_manual['id']}/thread")
    assert adopted.status_code == 200
    assert adopted.json() == {
        "agent_id": warm_manual["id"],
        "conversation_id": manual_conv.id,
    }
    # Re-selecting returns the exact same conversation id.
    assert client.get(f"/v1/omni-agents/{warm_manual['id']}/thread").json() == {
        "agent_id": warm_manual["id"],
        "conversation_id": manual_conv.id,
    }

    # Leftover empty hostless/runnerless zombie threads (e.g. from earlier pre-creation) are
    # archived on GET /thread so callers rebind to a live host-backed session instead.
    zombie_agent = client.post("/v1/omni-agents", json={"name": "Legacy Agent"}).json()
    zombie_conv = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=zombie_agent["id"],
        title="Legacy hollow thread",
        labels={"omni_agent_thread": zombie_agent["id"]},
    )
    rebound_res = client.get(f"/v1/omni-agents/{zombie_agent['id']}/thread")
    assert rebound_res.status_code == 200
    assert rebound_res.json() == {"agent_id": zombie_agent["id"], "conversation_id": None}
    archived_zombie = conv_store.get_conversation(zombie_conv.id)
    assert archived_zombie is not None and archived_zombie.archived is True

    # Task filing + working feed + task chat open (including "medium" priority from frontend).
    filed = client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        json={
            "title": "Investigate 5xx spike",
            "description": "Check Grafana dashboard",
            "priority": "medium",
            "target_date": "2027-01-15",
        },
    )
    assert filed.status_code == 200
    task_id = filed.json()["id"]
    assert filed.json()["project_id"] == agent_id
    assert filed.json()["priority"] == 2
    assert filed.json()["labels"] == []
    stored_task = app.state.omni_agents.store.get_task(task_id)
    assert stored_task is not None
    assert stored_task.description == "Check Grafana dashboard"
    assert stored_task.requester_session_id == c1.id

    # Mark task running in the orchestration state machine and verify /working reflects it.
    app.state.omni_agents.state_machine.transition_task(
        task_id,
        TaskLifecycleState.RUNNING,
        change_summary="worker started",
    )
    working = client.get("/v1/omni-agents/working")
    assert working.status_code == 200
    assert agent_id in working.json()["agents"]
    assert {"project_id": agent_id, "ticket_id": task_id} in working.json()["tasks"]

    opened_chat = client.post(f"/v1/omni-agents/{agent_id}/tasks/{task_id}/chat")
    assert opened_chat.status_code == 200
    assert opened_chat.json()["conversation_id"] == c1.id

    # Settings sub-routes return well-formed 200 payloads instead of 404.
    assert client.get(f"/v1/omni-agents/{agent_id}/deletion").json()["sessions"] >= 1
    assert client.get(f"/v1/omni-agents/{agent_id}/spend").json()["object"] == "omni_agent.spend"
    assert client.get(f"/v1/omni-agents/{agent_id}/sources").json()["data"] == []
    assert client.get(f"/v1/omni-agents/{agent_id}/standing-approvals").json()["data"] == []
    assert (
        client.get(f"/v1/omni-agents/{agent_id}/slack/app").json()["object"]
        == "omni_agent.slack_app"
    )
    assert client.post(f"/v1/omni-agents/{agent_id}/activate").json() == {"id": agent_id}


def test_multi_user_isolation_hides_other_owners_agents(tmp_path: Path) -> None:
    client, _app, _conv = _make_client(tmp_path, multi_user=True)
    alice = {"x-test-user": "alice@example.com"}
    bob = {"x-test-user": "bob@example.com"}

    created = client.post(
        "/v1/omni-agents",
        headers=alice,
        json={"name": "Alice Chief of Staff"},
    )
    assert created.status_code == 200
    alice_agent_id = created.json()["id"]

    # Bob cannot read, update, delete, or fetch the thread of Alice's agent.
    assert client.get(f"/v1/omni-agents/{alice_agent_id}", headers=bob).status_code == 404
    assert (
        client.patch(
            f"/v1/omni-agents/{alice_agent_id}",
            headers=bob,
            json={"name": "Hijacked"},
        ).status_code
        == 404
    )
    assert client.delete(f"/v1/omni-agents/{alice_agent_id}", headers=bob).status_code == 404
    assert client.get(f"/v1/omni-agents/{alice_agent_id}/thread", headers=bob).status_code == 404

    # Each user gets their own distinct built-in Omni.
    alice_omni = client.get("/v1/omni-agents", headers=alice).json()["data"][0]
    bob_omni = client.get("/v1/omni-agents", headers=bob).json()["data"][0]
    assert alice_omni["id"] != bob_omni["id"]

    # Bob cannot claim Alice's conversation via his own agent's thread or task-chat endpoints.
    alice_conv = _conv.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=alice_agent_id,
        title="Alice private thread",
    )
    _app.state.permission_store.grant("alice@example.com", alice_conv.id, LEVEL_OWNER)
    assert (
        client.put(
            f"/v1/omni-agents/{bob_omni['id']}/thread",
            headers=bob,
            json={"conversation_id": alice_conv.id},
        ).status_code
        == 404
    )
    assert (
        client.put(
            f"/v1/omni-agents/{bob_omni['id']}/tasks/t-1/chat",
            headers=bob,
            json={"conversation_id": alice_conv.id},
        ).status_code
        == 404
    )

    refetched_alice = _conv.get_conversation(alice_conv.id)
    assert refetched_alice is not None
    assert refetched_alice.archived is False
    assert refetched_alice.labels == {}


def test_active_and_deleted_agents_are_hidden_from_project_endpoints(tmp_path: Path) -> None:
    """Active and deleted Omni Agents never leak into project listing endpoints."""
    client, _app, _conv = _make_client(tmp_path)

    regular = client.post("/v1/projects", json={"name": "Regular Project"})
    assert regular.status_code == 200
    regular_id = regular.json()["id"]

    agent_res = client.post("/v1/omni-agents", json={"name": "Temp Eval Agent"})
    assert agent_res.status_code == 200
    agent_id = agent_res.json()["id"]

    def _listed_project_ids() -> tuple[set[str], set[str]]:
        v1_projects = {p["id"] for p in client.get("/v1/projects").json()["data"]}
        session_projects = {p["id"] for p in client.get("/v1/sessions/projects").json()}
        return v1_projects, session_projects

    v1_before, sess_before = _listed_project_ids()
    assert regular_id in v1_before
    assert regular_id in sess_before
    assert agent_id not in v1_before
    assert agent_id not in sess_before

    assert client.delete(f"/v1/omni-agents/{agent_id}").status_code == 200
    active_agents = {a["id"] for a in client.get("/v1/omni-agents").json()["data"]}
    assert agent_id not in active_agents

    v1_after, sess_after = _listed_project_ids()
    assert regular_id in v1_after
    assert regular_id in sess_after
    assert agent_id not in v1_after
    assert agent_id not in sess_after


def test_projects_isolation_order_transfer_and_warm_race_guards(tmp_path: Path) -> None:
    client, _app, conv_store = _make_client(tmp_path)

    # Create a plain project and two Omni Agents.
    plain_proj = client.post("/v1/projects", json={"name": "Plain Workspace"}).json()
    a1 = client.post("/v1/omni-agents", json={"name": "Agent Alpha"}).json()
    a2 = client.post("/v1/omni-agents", json={"name": "Agent Beta"}).json()

    # Omni Agents are hidden from /v1/projects and protected from generic PATCH/DELETE.
    project_ids = [p["id"] for p in client.get("/v1/projects").json()["data"]]
    assert plain_proj["id"] in project_ids
    assert a1["id"] not in project_ids
    assert a2["id"] not in project_ids
    assert client.patch(f"/v1/projects/{a1['id']}", json={"name": "Corrupted"}).status_code == 404
    assert client.delete(f"/v1/projects/{a1['id']}").status_code == 404

    # Saving agent order does not overwrite the Projects sidebar order.
    assert (
        client.put(
            "/v1/projects/order", json={"ordered_project_ids": [plain_proj["id"]]}
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/v1/omni-agents/order", json={"ordered_agent_ids": [a2["id"], a1["id"]]}
        ).status_code
        == 204
    )
    assert client.get("/v1/projects/order").json()["ordered_project_ids"] == [plain_proj["id"]]
    listed_ids = [a["id"] for a in client.get("/v1/omni-agents").json()["data"]]
    assert listed_ids[1:3] == [a2["id"], a1["id"]]

    # Owner cannot self-accept a transfer addressed to someone else.
    transferred = client.post(
        f"/v1/omni-agents/{a1['id']}/transfer",
        json={"to": "recipient@example.com"},
    )
    assert transferred.status_code == 200
    assert client.post(f"/v1/omni-agents/{a1['id']}/identity").status_code == 403

    # Warm agent with an existing conversation is not deleted by racing discard-warm.
    warm = client.post("/v1/omni-agents", json={"warm": True}).json()
    conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=warm["id"],
        title="First turn landed",
    )
    assert client.post(f"/v1/omni-agents/{warm['id']}/discard-warm").status_code == 204
    assert client.get(f"/v1/omni-agents/{warm['id']}").status_code == 200


def test_agent_spend_aggregates_monthly_sessions_and_task_chats(tmp_path: Path) -> None:
    client, _app, conv_store = _make_client(tmp_path)
    agent = client.post("/v1/omni-agents", json={"name": "Budgeted Agent"}).json()
    agent_id = agent["id"]

    # Coordination ($0.25) + task chat ($0.50) + archived ($0.10) + unpriced session.
    coord = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Coordination",
    )
    conv_store.set_session_usage(coord.id, {"total_cost_usd": 0.25, "input_tokens": 500})

    task_conv = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Task chat",
    )
    conv_store.set_labels(task_conv.id, {"omni_agent_task_chat": "task-42"})
    conv_store.set_session_usage(task_conv.id, {"by_model": {"m1": {"cost_usd": 0.50}}})

    archived = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Archived this month",
    )
    conv_store.set_session_usage(archived.id, {"total_cost_usd": 0.10})
    conv_store.update_conversation(archived.id, archived=True)

    unpriced = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Unpriced tokens",
    )
    conv_store.set_session_usage(unpriced.id, {"input_tokens": 1200, "output_tokens": 300})

    # Set a $0.80 monthly limit (800_000 micros); total spend is $0.85 -> over_limit=True.
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 800_000},
        ).status_code
        == 200
    )

    spend = client.get(f"/v1/omni-agents/{agent_id}/spend").json()
    assert spend["tracked"] is True
    assert spend["spent_micros"] == 850_000
    assert spend["limit_micros"] == 800_000
    assert spend["remaining_micros"] == 0
    assert spend["over_limit"] is True
    assert "unpriced_sessions" in spend["approximation_reasons"]
    assert spend["tasks"]["status"] == "ready"
    assert spend["tasks"]["days"] >= 1
    assert spend["tasks"]["by_task"] == {"task-42": 500_000}
    assert spend["tasks"]["coordination_micros"] == 350_000


def test_plain_dispatch_pauses_with_budget_exhausted_when_monthly_limit_exceeded(
    tmp_path: Path,
) -> None:
    client, app, conv_store = _make_client(tmp_path)
    agent = client.post("/v1/omni-agents", json={"name": "Capped Agent"}).json()
    agent_id = agent["id"]

    # Record $1.00 spent this month and set limit to $0.50.
    conv = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Prior turn",
    )
    conv_store.set_session_usage(conv.id, {"total_cost_usd": 1.00})
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 500_000},
        ).status_code
        == 200
    )

    # Dispatching a plain task pauses cleanly without launching a worker.
    filed = client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        json={"title": "Run nightly report", "description": "Read-only summary"},
    )
    assert filed.status_code == 200
    task_id = filed.json()["id"]

    runtime = app.state.omni_agents
    paused, card = runtime.dispatcher.dispatch(task_id, worker_session_id="should-not-launch")
    assert paused.state == TaskLifecycleState.PAUSED_BUDGET
    assert paused.worker_session_id is None
    assert card is not None and card.state == TaskLifecycleState.PAUSED_BUDGET

    notices, _ = runtime.store.list_system_notices("")
    budget_notices = [n for n in notices if n.notice_kind.value == "budget_exhausted"]
    assert len(budget_notices) == 1
    assert "monthly spend limit" in budget_notices[0].message.lower()


def test_interactive_chat_and_task_chat_enforce_monthly_spend_limit_and_unblock_on_raise(
    tmp_path: Path,
) -> None:
    import pytest

    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.omni_agents.agent_service import TASK_CHAT_LABEL_KEY, THREAD_LABEL_KEY

    client, app, conv_store = _make_client(tmp_path)
    agent = client.post("/v1/omni-agents", json={"name": "Capped Chat Agent"}).json()
    agent_id = agent["id"]

    # Record $4.28 spent this month and cap at $0.01 (10_000 micros).
    runtime_agent_id = uuid.uuid4().hex
    live_host_id = uuid.uuid4().hex
    thread = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Main thread",
        agent_id=runtime_agent_id,
        host_id=live_host_id,
        workspace="/tmp/workspace",
        harness_override="claude",
        model_override="claude-sonnet",
    )
    conv_store.set_labels(thread.id, {THREAD_LABEL_KEY: agent_id})
    conv_store.set_session_usage(thread.id, {"total_cost_usd": 4.28})
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 10_000},
        ).status_code
        == 200
    )

    runtime = app.state.omni_agents
    delivered_turns: list[tuple[str, Any, str | None]] = []

    class _RecordingTurnDelivery:
        async def deliver(self, session_id: str, request: Any) -> bool | None:
            # worker_session_id must already be persisted before the turn begins so
            # fast SessionTurnEnd completion events cannot race the DB write.
            bound = runtime.store.get_task_by_worker_session(session_id)
            delivered_turns.append((session_id, request, bound.id if bound is not None else None))
            return True

    app.state.turn_delivery = _RecordingTurnDelivery()
    thread_conv = conv_store.get_conversation(thread.id)
    assert thread_conv is not None

    # 1) Main chat send is refused before reaching a runner.
    with pytest.raises(OmnigentError) as exc_info:
        runtime.enforce_session_budget(thread_conv, user_id=None)
    assert exc_info.value.code == ErrorCode.CONFLICT
    assert "$4.28 / $0.01" in exc_info.value.message

    # 2) "Chat about this task" on the main thread refuses the turn AND pauses the agent's
    #    queued task into PAUSED_BUDGET via structured store state (no message-prose regex).
    filed = client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        json={"title": "Review handoff", "description": "Read-only review"},
    )
    assert filed.status_code == 200
    task_id = filed.json()["id"]

    with pytest.raises(OmnigentError) as task_exc:
        runtime.enforce_session_budget(thread_conv, user_id=None)
    assert task_exc.value.code == ErrorCode.CONFLICT
    paused_task = runtime.store.get_task(task_id)
    assert paused_task is not None and paused_task.state == TaskLifecycleState.PAUSED_BUDGET

    # 3) Dedicated task chat (omni_agent_task_chat label) also refuses and pauses a second task.
    filed_two = client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        json={"title": "Second review", "description": "Dedicated task chat"},
    )
    assert filed_two.status_code == 200
    task_two_id = filed_two.json()["id"]
    task_chat = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Task chat",
    )
    conv_store.set_labels(task_chat.id, {TASK_CHAT_LABEL_KEY: task_two_id})
    task_chat_conv = conv_store.get_conversation(task_chat.id)
    assert task_chat_conv is not None

    with (
        patch.object(runtime.store, "get_tasks", wraps=runtime.store.get_tasks) as get_tasks,
        patch.object(runtime.store, "get_task", wraps=runtime.store.get_task) as get_task,
        pytest.raises(OmnigentError) as chat_exc,
    ):
        runtime.enforce_session_budget(task_chat_conv, user_id=None)
    assert chat_exc.value.code == ErrorCode.CONFLICT
    # The linked task is read in one batch, not one lookup per candidate.
    get_task.assert_not_called()
    assert [c.args for c in get_tasks.call_args_list if c.args[0] is None] == [
        (None, [task_two_id])
    ]
    paused_two = runtime.store.get_task(task_two_id)
    assert paused_two is not None and paused_two.state == TaskLifecycleState.PAUSED_BUDGET

    # Single grouped systemic notice (no duplicate banners).
    notices, _ = runtime.store.list_system_notices("")
    budget_notices = [n for n in notices if n.notice_kind.value == "budget_exhausted"]
    assert len(budget_notices) == 1

    # 4) Raising the monthly limit above spend automatically unblocks paused tasks,
    #    clears the stale "Monthly spend limit reached" summary, dispatches them on
    #    PlainTaskDispatcher, and allows chat.
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 10_000_000},
        ).status_code
        == 200
    )
    resumed_one = runtime.store.get_task(task_id)
    resumed_two = runtime.store.get_task(task_two_id)
    assert resumed_one is not None and resumed_one.state == TaskLifecycleState.RUNNING
    assert resumed_one.worker_session_id is not None
    assert resumed_one.host_id == live_host_id
    assert resumed_one.change_summary == "Started: Review handoff"
    assert resumed_two is not None and resumed_two.state == TaskLifecycleState.RUNNING
    assert resumed_two.worker_session_id is not None
    assert resumed_two.host_id == live_host_id
    assert resumed_two.change_summary == "Started: Second review"

    # Both resumed workers inherited the agent's live host/workspace/harness and had real turns
    # delivered after worker_session_id was committed to the store.
    delivered_by_session = {sid: (req, bound_id) for sid, req, bound_id in delivered_turns}
    assert resumed_one.worker_session_id in delivered_by_session
    assert resumed_two.worker_session_id in delivered_by_session
    req_one, bound_one = delivered_by_session[resumed_one.worker_session_id]
    assert bound_one == task_id
    assert "Review handoff" in req_one.text
    worker_conv_one = conv_store.get_conversation(resumed_one.worker_session_id)
    assert worker_conv_one is not None
    assert worker_conv_one.host_id == live_host_id
    assert worker_conv_one.workspace == "/tmp/workspace"
    assert worker_conv_one.agent_id == runtime_agent_id
    assert worker_conv_one.harness_override == "claude"
    assert worker_conv_one.model_override == "claude-sonnet"

    # Chat is now permitted again.
    runtime.enforce_session_budget(thread_conv, user_id=None)

    # 5) Opening "Chat about this task" keeps the resumed task running.
    chat_open = client.post(f"/v1/omni-agents/{agent_id}/tasks/{task_id}/chat")
    assert chat_open.status_code == 200
    running_one = runtime.store.get_task(task_id)
    assert running_one is not None and running_one.state == TaskLifecycleState.RUNNING

    # 6) Explicitly marking a task done succeeds via the state machine.
    completed_two, _ = runtime.state_machine.transition_task(
        task_two_id, TaskLifecycleState.DONE, change_summary="Marked done"
    )
    assert completed_two.state == TaskLifecycleState.DONE


def test_clearing_monthly_limit_clears_stale_latest_update_and_dispatches_via_plain_dispatcher(
    tmp_path: Path,
) -> None:
    """Clearing monthly_limit_micros to None clears stale budget text and resumes execution."""
    import pytest

    from omnigent.errors import OmnigentError
    from omnigent.omni_agents.agent_service import THREAD_LABEL_KEY

    client, app, conv_store = _make_client(tmp_path, multi_user=True)
    headers = {"x-test-user": "alice@example.com"}
    agent = client.post(
        "/v1/omni-agents", json={"name": "Clear Cap Agent"}, headers=headers
    ).json()
    agent_id = agent["id"]

    runtime_agent_id = uuid.uuid4().hex
    live_host_id = uuid.uuid4().hex
    thread = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Main thread",
        agent_id=runtime_agent_id,
        host_id=live_host_id,
        workspace="/tmp/workspace",
    )
    app.state.permission_store.ensure_user("alice@example.com")
    app.state.permission_store.grant("alice@example.com", thread.id, LEVEL_OWNER)
    conv_store.set_labels(thread.id, {THREAD_LABEL_KEY: agent_id})
    conv_store.set_session_usage(thread.id, {"total_cost_usd": 4.84})
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 10_000},
            headers=headers,
        ).status_code
        == 200
    )

    filed = client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        json={"title": "Audit release notes", "description": "Check changelog"},
        headers=headers,
    )
    assert filed.status_code == 200
    task_id = filed.json()["id"]

    runtime = app.state.omni_agents
    delivered: list[str] = []

    class _RecordingTurnDelivery:
        async def deliver(self, session_id: str, request: Any) -> bool | None:
            delivered.append(session_id)
            return True

    app.state.turn_delivery = _RecordingTurnDelivery()
    thread_conv = conv_store.get_conversation(thread.id)
    assert thread_conv is not None
    with pytest.raises(OmnigentError):
        runtime.enforce_session_budget(thread_conv, user_id="alice@example.com")

    paused_task = runtime.store.get_task(task_id)
    assert paused_task is not None
    assert paused_task.state == TaskLifecycleState.PAUSED_BUDGET
    assert paused_task.change_summary == "Monthly spend limit reached"

    # Clearing the limit to None unblocks, clears stale change_summary, and delivers a worker turn.
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": None},
            headers=headers,
        ).status_code
        == 200
    )
    resumed_task = runtime.store.get_task(task_id)
    assert resumed_task is not None
    assert resumed_task.state == TaskLifecycleState.RUNNING
    assert resumed_task.blocker_group_key is None
    assert resumed_task.worker_session_id is not None
    assert resumed_task.worker_session_id in delivered
    assert resumed_task.change_summary == "Started: Audit release notes"
    assert "Monthly spend limit reached" not in resumed_task.change_summary

    # When the worker turn completes, the reconciler transitions the task to DONE.
    from omnigent.factory.runtime import SessionTurnEnd

    worker_conv = conv_store.get_conversation(resumed_task.worker_session_id)
    assert worker_conv is not None
    runtime.reconciler.on_turn_ended(
        SessionTurnEnd(
            conversation=worker_conv,
            owner_id="alice@example.com",
            status="completed",
            result_summary="Release notes audited; all entries verified.",
        )
    )
    done_task = runtime.store.get_task(task_id)
    assert done_task is not None
    assert done_task.state == TaskLifecycleState.DONE
    assert done_task.result_summary == "Release notes audited; all entries verified."


def test_budget_unblock_without_live_host_or_refused_delivery_surfaces_stuck_notice(
    tmp_path: Path,
) -> None:
    """Budget unblock must never hang in RUNNING/Started when no host or delivery is available."""
    import pytest

    from omnigent.errors import OmnigentError
    from omnigent.omni_agents.agent_service import THREAD_LABEL_KEY
    from omnigent.omni_agents.models import NoticeActionKind, SystemNoticeKind

    client, app, conv_store = _make_client(tmp_path)
    agent = client.post("/v1/omni-agents", json={"name": "Unbound Host Agent"}).json()
    agent_id = agent["id"]

    # Case 1: Agent thread has no host_id bound.
    thread = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Main thread",
        agent_id=uuid.uuid4().hex,
    )
    conv_store.set_labels(thread.id, {THREAD_LABEL_KEY: agent_id})
    conv_store.set_session_usage(thread.id, {"total_cost_usd": 2.0})
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 10_000},
        ).status_code
        == 200
    )

    filed = client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        json={"title": "Verify unbound host recovery", "description": "Must surface Stuck"},
    )
    assert filed.status_code == 200
    task_id = filed.json()["id"]

    runtime = app.state.omni_agents
    thread_conv = conv_store.get_conversation(thread.id)
    assert thread_conv is not None
    with pytest.raises(OmnigentError):
        runtime.enforce_session_budget(thread_conv, user_id=None)
    assert runtime.store.get_task(task_id).state == TaskLifecycleState.PAUSED_BUDGET  # type: ignore[union-attr]

    # Raising the limit clears the budget pause and surfaces STUCK instead of hanging in RUNNING.
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 5_000_000},
        ).status_code
        == 200
    )
    stuck_task = runtime.store.get_task(task_id)
    assert stuck_task is not None
    assert stuck_task.state == TaskLifecycleState.STUCK
    assert stuck_task.blocker_group_key == f"dispatch:agent:{agent_id}"
    notices, _ = runtime.store.list_system_notices("")
    dispatch_notices = [
        n for n in notices if n.notice_kind == SystemNoticeKind.HARNESS_UNAVAILABLE
    ]
    assert len(dispatch_notices) == 1
    assert dispatch_notices[0].action_kind == NoticeActionKind.BULK_UNBLOCK

    # Case 2: Host is bound, but turn_delivery refuses the turn (returns False).
    conv_store.update_conversation(thread.id, archived=True)
    bound_thread = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Bound thread",
        agent_id=uuid.uuid4().hex,
        host_id=uuid.uuid4().hex,
        workspace="/tmp/ws",
    )
    conv_store.set_labels(bound_thread.id, {THREAD_LABEL_KEY: agent_id})
    conv_store.set_session_usage(bound_thread.id, {"total_cost_usd": 2.0})

    class _RefusingTurnDelivery:
        async def deliver(self, session_id: str, request: Any) -> bool | None:
            return False

    app.state.turn_delivery = _RefusingTurnDelivery()

    # Re-cap and pause a second task, then clear the cap to trigger refused delivery.
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 10_000},
        ).status_code
        == 200
    )
    filed_two = client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        json={"title": "Verify refused delivery recovery", "description": "Must surface Stuck"},
    )
    assert filed_two.status_code == 200
    task_two_id = filed_two.json()["id"]
    thread_conv_two = conv_store.get_conversation(bound_thread.id)
    assert thread_conv_two is not None
    with pytest.raises(OmnigentError):
        runtime.enforce_session_budget(thread_conv_two, user_id=None)
    assert runtime.store.get_task(task_two_id).state == TaskLifecycleState.PAUSED_BUDGET  # type: ignore[union-attr]

    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": None},
        ).status_code
        == 200
    )
    stuck_two = runtime.store.get_task(task_two_id)
    assert stuck_two is not None
    assert stuck_two.state == TaskLifecycleState.STUCK
    assert stuck_two.blocker_group_key == f"dispatch:agent:{agent_id}"


def test_budget_unblock_clears_stale_latest_update_even_without_worker_launcher(
    tmp_path: Path,
) -> None:
    """When PlainTaskDispatcher cannot auto-launch, unblocked tasks still clear stale text."""
    import pytest

    from omnigent.errors import OmnigentError
    from omnigent.omni_agents.agent_service import THREAD_LABEL_KEY

    client, app, conv_store = _make_client(tmp_path, multi_user=True)
    headers = {"x-test-user": "alice@example.com"}
    agent = client.post(
        "/v1/omni-agents", json={"name": "Manual Resume Agent"}, headers=headers
    ).json()
    agent_id = agent["id"]

    thread = conv_store.create_conversation(
        conversation_id=uuid.uuid4().hex,
        project_id=agent_id,
        title="Main thread",
    )
    conv_store.set_labels(thread.id, {THREAD_LABEL_KEY: agent_id})
    conv_store.set_session_usage(thread.id, {"total_cost_usd": 4.84})
    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 10_000},
            headers=headers,
        ).status_code
        == 200
    )

    filed = client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        json={"title": "Queued follow-up", "description": "Needs manual pickup"},
        headers=headers,
    )
    assert filed.status_code == 200
    task_id = filed.json()["id"]

    runtime = app.state.omni_agents
    runtime.dispatcher._worker_launcher = None
    thread_conv = conv_store.get_conversation(thread.id)
    assert thread_conv is not None
    with pytest.raises(OmnigentError):
        runtime.enforce_session_budget(thread_conv, user_id="alice@example.com")

    assert (
        client.patch(
            f"/v1/omni-agents/{agent_id}",
            json={"monthly_limit_micros": 12_000_000},
            headers=headers,
        ).status_code
        == 200
    )
    resumed_task = runtime.store.get_task(task_id)
    assert resumed_task is not None
    assert resumed_task.state == TaskLifecycleState.QUEUED
    assert resumed_task.blocker_group_key is None
    assert resumed_task.change_summary == "Spend limit updated — re-queued for execution"


def test_open_task_chat_is_read_only_and_preserves_queued_task_state(tmp_path: Path) -> None:
    """Clicking 'Chat about this task' is navigational and must not start a queued task."""
    client, app, _conv_store = _make_client(tmp_path, multi_user=True)
    headers = {"x-test-user": "alice@example.com"}
    agent = client.post(
        "/v1/omni-agents", json={"name": "Read-Only Chat Agent"}, headers=headers
    ).json()
    agent_id = agent["id"]

    filed = client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        json={"title": "Queued lookup", "description": "Waiting for worker"},
        headers=headers,
    )
    assert filed.status_code == 200
    task_id = filed.json()["id"]

    runtime = app.state.omni_agents
    before = runtime.store.get_task(task_id)
    assert before is not None
    assert before.state == TaskLifecycleState.QUEUED
    original_summary = before.change_summary

    opened = client.post(f"/v1/omni-agents/{agent_id}/tasks/{task_id}/chat", headers=headers)
    assert opened.status_code == 200
    assert opened.json()["ticket_id"] == task_id

    after = runtime.store.get_task(task_id)
    assert after is not None
    assert after.state == TaskLifecycleState.QUEUED
    assert after.change_summary == original_summary
    assert after.change_summary != "Opened task chat"
