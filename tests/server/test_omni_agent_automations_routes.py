"""Automations aimed at an Omni Agent, through the real routes: who may aim, edit and read them."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents.automations import outcome_label_keys, resolve_run_outcome
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.auth import (
    LEVEL_EDIT,
    LEVEL_MANAGE,
    LEVEL_OWNER,
    UnifiedAuthProvider,
)
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.omni_agents import agent_icon
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore

ALICE, BOB = "alice@example.com", "bob@example.com"
AS_ALICE = {"X-Forwarded-Email": ALICE}
AS_BOB = {"X-Forwarded-Email": BOB}
AGENT_CONFIG = {
    "omni_agent": {"v": 1, "description": "Triage", "instructions": "", "builtin": None}
}
VALID_RRULE = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0"
MANAGER_ONLY = "Only this agent's Managers can"


@pytest.fixture()
def app(runtime_init: None, db_uri: str, tmp_path: Path) -> FastAPI:
    artifacts = LocalArtifactStore(str(tmp_path / "artifacts"))
    built = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifacts,
        agent_cache=AgentCache(artifact_store=artifacts, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
        permission_store=SqlAlchemyPermissionStore(db_uri),
        scheduled_task_store=SqlAlchemyScheduledTaskStore(db_uri),
        auth_provider=UnifiedAuthProvider(source="header"),
        feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": "factory"}),
        project_access_provider=SqlProjectShareProvider(db_uri),
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE, is_admin=False)
    permissions.ensure_user(BOB, is_admin=False)
    yield built
    built.state.factory.close()


@pytest.fixture()
async def client(app: FastAPI) -> httpx.AsyncClient:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


def _agent(db_uri: str) -> str:
    """An Omni Agent owned by Alice, with its factory settings on."""
    agent_id = uuid.uuid4().hex
    SqlAlchemyProjectStore(db_uri).create(agent_id, "Triage agent", ALICE, config=AGENT_CONFIG)
    SqlAlchemyFactorySettingsStore(db_uri).update(
        agent_id, actor_user_id=ALICE, changes={"enabled": True}
    )
    return agent_id


def _share(db_uri: str, agent_id: str, level: int) -> None:
    """Give Bob *level* on the agent, replacing any earlier grant."""
    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, BOB, level, actor=ALICE)


def _body(db_uri: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "triage the queue",
        "prompt": "Check the queue for new incidents.",
        "rrule": VALID_RRULE,
        "agent_id": _harness_agent(db_uri),
        "timezone": "America/Los_Angeles",
    }
    body.update(overrides)
    return body


def _harness_agent(db_uri: str) -> str:
    """A stored agent the automation runs; the routes only check that it exists."""
    agent_id = uuid.uuid4().hex
    SqlAlchemyAgentStore(db_uri).create(
        agent_id=agent_id, name=f"triage-harness-{agent_id}", bundle_location=f"{agent_id}/bundle"
    )
    return agent_id


async def _create_for_agent(
    client: httpx.AsyncClient, db_uri: str, agent_id: str, headers: dict[str, str]
) -> httpx.Response:
    return await client.post(
        "/v1/scheduled-tasks", json=_body(db_uri, omni_agent_id=agent_id), headers=headers
    )


@pytest.mark.asyncio
async def test_owner_aims_an_automation_at_their_agent(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    response = await _create_for_agent(client, db_uri, agent_id, AS_ALICE)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["project_id"] == agent_id
    assert body["omni_agent_id"] == agent_id
    assert body["omni_agent"] == {
        "id": agent_id,
        "name": "Triage agent",
        "builtin": None,
        "icon": agent_icon(agent_id, None, None),
        "can_manage": True,
    }


@pytest.mark.asyncio
async def test_editor_cannot_aim_an_automation_but_manager_can(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    _share(db_uri, agent_id, LEVEL_EDIT)
    refused = await _create_for_agent(client, db_uri, agent_id, AS_BOB)
    assert refused.status_code == 403, refused.text
    assert MANAGER_ONLY in refused.json()["error"]["message"]

    _share(db_uri, agent_id, LEVEL_MANAGE)
    allowed = await _create_for_agent(client, db_uri, agent_id, AS_BOB)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["omni_agent"]["can_manage"] is True


@pytest.mark.asyncio
async def test_editor_downgraded_from_manager_cannot_change_the_automation(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    _share(db_uri, agent_id, LEVEL_MANAGE)
    created = await _create_for_agent(client, db_uri, agent_id, AS_BOB)
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]

    _share(db_uri, agent_id, LEVEL_EDIT)
    renamed = await client.patch(
        f"/v1/scheduled-tasks/{task_id}", json={"name": "renamed"}, headers=AS_BOB
    )
    paused = await client.patch(
        f"/v1/scheduled-tasks/{task_id}", json={"state": "paused"}, headers=AS_BOB
    )
    ran = await client.post(f"/v1/scheduled-tasks/{task_id}/run", headers=AS_BOB)
    deleted = await client.delete(f"/v1/scheduled-tasks/{task_id}", headers=AS_BOB)
    for response in (renamed, paused, ran, deleted):
        assert response.status_code == 403, response.text
        assert MANAGER_ONLY in response.json()["error"]["message"]

    # Bob's automation stays his: the refused calls left it unchanged.
    view = await client.get(f"/v1/scheduled-tasks/{task_id}", headers=AS_BOB)
    assert view.status_code == 200, view.text
    assert view.json()["name"] == "triage the queue"
    assert view.json()["state"] == "active"


@pytest.mark.asyncio
async def test_automation_without_an_agent_has_null_agent_fields(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    created = await client.post("/v1/scheduled-tasks", json=_body(db_uri), headers=AS_ALICE)
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["project_id"] is None
    assert body["omni_agent_id"] is None
    assert body["omni_agent"] is None

    renamed = await client.patch(
        f"/v1/scheduled-tasks/{body['id']}", json={"name": "still plain"}, headers=AS_ALICE
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["omni_agent"] is None


@pytest.mark.asyncio
async def test_runs_report_the_agent_outcome_and_filed_ticket(
    client: httpx.AsyncClient, app: FastAPI, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    created = await _create_for_agent(client, db_uri, agent_id, AS_ALICE)
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]

    conversations = SqlAlchemyConversationStore(db_uri)
    conversation = conversations.create_conversation(title="automation run")
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, conversation.id, LEVEL_OWNER)
    conversations.append(
        conversation.id,
        [
            NewConversationItem(
                type="message",
                response_id="turn",
                data=MessageData(
                    role="assistant",
                    agent="triage",
                    content=[
                        {"type": "output_text", "text": "TASK: Rotate the leaked key\nStill live."}
                    ],
                ),
            )
        ],
    )
    run_id = uuid.uuid4().hex
    SqlAlchemyScheduledTaskStore(db_uri).create_run(
        run_id,
        task_id,
        "succeeded",
        scheduled_at=1,
        conversation_id=conversation.id,
        finished_at=2,
    )
    run = SqlAlchemyScheduledTaskStore(db_uri).list_runs(task_id)[0][0]
    assert resolve_run_outcome(
        task=app.state.scheduled_task_store.get(task_id),
        run=run,
        conversation_store=conversations,
        factory=app.state.factory,
        project=SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE),
    )

    listed = await client.get(f"/v1/scheduled-tasks/{task_id}/runs", headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    row = listed.json()["runs"][0]
    assert row["agent_outcome"] == "Made a task: Rotate the leaked key"
    assert row["agent_ticket"]["project_id"] == agent_id
    assert row["agent_ticket"]["title"] == "Rotate the leaked key"
    assert row["agent_ticket"]["number"] is not None
    assert outcome_label_keys(run_id)[0] in conversations.get_labels(
        conversation.id, outcome_label_keys(run_id)
    )


CAROL = "carol@example.com"
AS_CAROL = {"X-Forwarded-Email": CAROL}


@pytest.mark.asyncio
async def test_agent_managers_see_and_manage_every_automation_aimed_at_it(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    SqlAlchemyPermissionStore(db_uri).ensure_user(CAROL, is_admin=False)
    agent_id = _agent(db_uri)
    _share(db_uri, agent_id, LEVEL_MANAGE)
    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_EDIT, actor=ALICE)
    created = await _create_for_agent(client, db_uri, agent_id, AS_BOB)
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]

    # Alice owns the agent, not Bob's automation, and sees and opens it.
    listed = await client.get(
        "/v1/scheduled-tasks/shared", params={"project_id": agent_id}, headers=AS_ALICE
    )
    assert listed.status_code == 200, listed.text
    rows = listed.json()["scheduled_tasks"]
    assert [row["id"] for row in rows] == [task_id]
    assert rows[0]["omni_agent"]["can_manage"] is True
    opened = await client.get(f"/v1/scheduled-tasks/{task_id}", headers=AS_ALICE)
    assert opened.status_code == 200, opened.text
    runs = await client.get(f"/v1/scheduled-tasks/{task_id}/runs", headers=AS_ALICE)
    assert runs.status_code == 200, runs.text

    # She can pause and rename it, but what it runs stays Bob's to change.
    paused = await client.patch(
        f"/v1/scheduled-tasks/{task_id}",
        json={"state": "paused", "name": "triage, paused"},
        headers=AS_ALICE,
    )
    assert paused.status_code == 200, paused.text
    assert paused.json()["state"] == "paused"
    assert paused.json()["name"] == "triage, paused"
    reprompted = await client.patch(
        f"/v1/scheduled-tasks/{task_id}", json={"prompt": "Do something else."}, headers=AS_ALICE
    )
    assert reprompted.status_code == 403, reprompted.text
    assert "Only the automation's owner" in reprompted.text

    # An Editor of the agent sees none of it and can't touch it.
    hidden = await client.get(
        "/v1/scheduled-tasks/shared", params={"project_id": agent_id}, headers=AS_CAROL
    )
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["scheduled_tasks"] == []
    refused = await client.patch(
        f"/v1/scheduled-tasks/{task_id}", json={"state": "active"}, headers=AS_CAROL
    )
    assert refused.status_code == 404, refused.text
    carol_read = await client.get(f"/v1/scheduled-tasks/{task_id}", headers=AS_CAROL)
    assert carol_read.status_code == 404

    deleted = await client.delete(f"/v1/scheduled-tasks/{task_id}", headers=AS_ALICE)
    assert deleted.status_code == 200, deleted.text
    gone = await client.get(f"/v1/scheduled-tasks/{task_id}", headers=AS_BOB)
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_a_fresh_agent_lists_no_automations_for_its_owner(client: httpx.AsyncClient) -> None:
    created = await client.post("/v1/omni-agents", json={"name": "Fresh"}, headers=AS_ALICE)
    assert created.status_code in (200, 201), created.text
    agent_id = created.json()["id"]

    listed = await client.get(
        "/v1/scheduled-tasks/shared", params={"project_id": agent_id}, headers=AS_ALICE
    )
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"scheduled_tasks": [], "next_cursor": None}
    # Someone the agent isn't shared with still can't tell it exists.
    hidden = await client.get(
        "/v1/scheduled-tasks/shared", params={"project_id": agent_id}, headers=AS_BOB
    )
    assert hidden.status_code == 404, hidden.text


@pytest.mark.asyncio
async def test_run_now_on_a_copied_agents_automation_starts_under_the_copy(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh copy has no chat or saved host yet; its first run still starts as the copy."""
    import omnigent.omni_agents.folders as folders
    from omnigent.server.scheduled import fire
    from omnigent.server.scheduled.dispatch_scheduler import PersistentTaskScheduler
    from tests.server.scheduled.test_fire import FakeHostRegistry, FakeHostStore, _FakeHost

    original = _agent(db_uri)
    source = await _create_for_agent(client, db_uri, original, AS_ALICE)
    assert source.status_code == 200, source.text
    copy = uuid.uuid4().hex
    SqlAlchemyProjectStore(db_uri).create(copy, "Triage copy", ALICE, config=AGENT_CONFIG)
    settings = {k: source.json()[k] for k in ("name", "prompt", "rrule", "agent_id", "timezone")}
    copied = await client.post(
        "/v1/scheduled-tasks", json={**settings, "omni_agent_id": copy}, headers=AS_ALICE
    )
    assert copied.status_code == 200, copied.text
    assert copied.json()["host_id"] is None

    made: list[str] = []

    # Making the folder needs a live host tunnel; this records which folder the run asks for.
    async def _make(*, host_registry: Any, host_conn: Any, folder: str) -> str:
        made.append(folder)
        return "/home/alice/" + folder.removeprefix("~/")

    monkeypatch.setattr(folders, "materialize_agent_folder", _make)
    launched: list[Any] = []

    async def _launch(conv: Any, task: Any) -> None:
        launched.append((conv, task))

    host_id = uuid.uuid4().hex
    generation = app.state.scheduled_task_store.get(copied.json()["id"]).account_generation
    host = _FakeHost(host_id, ALICE, account_generation=generation, status="online")
    registry = FakeHostRegistry(online={host_id})
    registry.hosts = {host_id: host}
    deps = fire.FireDeps(
        scheduled_task_store=app.state.scheduled_task_store,
        agent_store=app.state.agent_store,
        conversation_store=app.state.factory.conversation_store,
        permission_store=app.state.permission_store,
        host_store=FakeHostStore({host_id: host}),
        host_registry=registry,
        app_state=app.state,
        agent_cache=app.state.factory.agent_cache,
        file_store=app.state.factory.file_store,
        artifact_store=app.state.factory.artifact_store,
        project_store=app.state.factory._project_store,
    )
    executor = fire.ClaimedRunExecutor(deps, launch_dispatch=_launch)
    scheduler = PersistentTaskScheduler(
        app.state.scheduled_task_store, executor.fire, executor.recover
    )
    app.state.scheduled_task_dispatch_enabled = True
    app.state.scheduled_task_scheduler = scheduler

    try:
        ran = await client.post(f"/v1/scheduled-tasks/{copied.json()['id']}/run", headers=AS_ALICE)
        assert ran.status_code == 202, ran.text
        await scheduler.poll_once()
        await asyncio.gather(*list(scheduler._startups.values()))
    finally:
        await scheduler.stop()

    [(conv, task)] = launched
    assert (task.project_id, task.host_id) == (copy, host_id)
    assert made == [f"~/omni-agents/triage-copy-{copy[:8]}"]
    assert task.workspace == f"/home/alice/omni-agents/triage-copy-{copy[:8]}"
    assert conv.workspace == task.workspace
