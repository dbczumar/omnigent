"""An agent board gets the sweep of every connected source only when it's asked for.

Run against the real server's stores: an automation's finished run is recorded as the
server records it, and the automations show in the same list the tray reads.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents.automations import (
    SWEEP_AUTOMATION_NAME,
    SWEEP_LINE,
    agent_run_brief,
    handled_label_keys,
    install_match_run_requester,
    match_label_key,
    match_routed_label_key,
    read_agent_project,
    resolve_run_outcome,
)
from omnigent.omni_agents.back_office import ensure_back_office
from omnigent.omni_agents.sweep import SWEEP_PROMPT, SWEEP_RRULE
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_OWNER, UnifiedAuthProvider
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore

pytestmark = pytest.mark.asyncio

ALICE, BOB = "alice@example.com", "bob@example.com"
AS_ALICE = {"X-Forwarded-Email": ALICE}
AS_BOB = {"X-Forwarded-Email": BOB}
AGENT_CONFIG = {
    "omni_agent": {"v": 1, "description": "Triage", "instructions": "", "builtin": None}
}
WEEKDAYS = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0"


@pytest.fixture()
def app(runtime_init: None, db_uri: str, tmp_path: Path) -> Iterator[FastAPI]:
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
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


def _agent(db_uri: str) -> str:
    agent_id = uuid.uuid4().hex
    SqlAlchemyProjectStore(db_uri).create(agent_id, "Triage agent", ALICE, config=AGENT_CONFIG)
    SqlAlchemyFactorySettingsStore(db_uri).update(
        agent_id, actor_user_id=ALICE, changes={"enabled": True}
    )
    return agent_id


def _harness_agent(db_uri: str) -> str:
    agent_id = uuid.uuid4().hex
    SqlAlchemyAgentStore(db_uri).create(
        agent_id=agent_id, name=f"triage-harness-{agent_id}", bundle_location=f"{agent_id}/bundle"
    )
    return agent_id


async def _watch(
    client: httpx.AsyncClient, db_uri: str, agent_id: str, headers: dict[str, str] = AS_ALICE
) -> str:
    made = await client.post(
        "/v1/scheduled-tasks",
        json={
            "name": "Weekday Slack watch",
            "prompt": "Check my Slack DMs for what needs me.",
            "rrule": WEEKDAYS,
            "agent_id": _harness_agent(db_uri),
            "timezone": "America/Los_Angeles",
            "omni_agent_id": agent_id,
        },
        headers=headers,
    )
    assert made.status_code == 200, made.text
    return made.json()["id"]


async def _sweeps(client: httpx.AsyncClient, agent_id: str) -> list[dict[str, Any]]:
    listed = await client.get("/v1/scheduled-tasks", headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    rows = listed.json()["scheduled_tasks"]
    return [
        row
        for row in rows
        if row["project_id"] == agent_id and row["name"] == SWEEP_AUTOMATION_NAME
    ]


def _finish_run(app: FastAPI, db_uri: str, task_id: str, reply: str) -> str:
    """Record a finished run of *task_id* that replied *reply*, as the server does; its id."""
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
                    content=[{"type": "output_text", "text": reply}],
                ),
            )
        ],
    )
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    run_id = uuid.uuid4().hex
    tasks.create_run(
        run_id,
        task_id,
        "succeeded",
        scheduled_at=1,
        conversation_id=conversation.id,
        finished_at=2,
    )
    task = tasks.get(task_id)
    assert task is not None and task.project_id is not None
    run = tasks.get_run(run_id)
    assert run is not None
    project = read_agent_project(app.state.factory, task.project_id, owner=task.user_id)
    assert project is not None
    assert resolve_run_outcome(
        task=task,
        run=run,
        conversation_store=conversations,
        factory=app.state.factory,
        project=project,
        task_store=tasks,
    )
    return run_id


NOTHING_NEW = "OUTCOME: Nothing new."


def retire_back_office(app: FastAPI, agent_id: str) -> None:
    """Retire the board's back office, so the tasks its sweep files are left unrouted."""
    project = read_agent_project(app.state.factory, agent_id, owner=ALICE)
    assert project is not None
    # Retiring needs the office to exist, as a Manager retires one that was made.
    assert ensure_back_office(app.state.factory, project)
    retired = app.state.factory.settings.set_retired(
        agent_id,
        BACK_OFFICE_IDENTITY_UUID,
        actor_user_id=ALICE,
        retirement={"retired_at": 1, "reason": "Retired by the test"},
    )
    assert retired is not None


async def make_sweep(client: httpx.AsyncClient, db_uri: str, agent_id: str) -> str:
    """The sweep made as the skills make it when asked: its id."""
    made = await client.post(
        "/v1/scheduled-tasks",
        json={
            "name": SWEEP_AUTOMATION_NAME,
            "prompt": SWEEP_PROMPT,
            "rrule": SWEEP_RRULE,
            "agent_id": _harness_agent(db_uri),
            "timezone": "UTC",
            "max_cost_usd": 1.0,
            "session_mode": "new",
            "omni_agent_id": agent_id,
        },
        headers=AS_ALICE,
    )
    assert made.status_code == 200, made.text
    return made.json()["id"]


async def _automation_names(client: httpx.AsyncClient, agent_id: str) -> list[str]:
    listed = await client.get("/v1/scheduled-tasks", headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    rows = listed.json()["scheduled_tasks"]
    return sorted(row["name"] for row in rows if row["project_id"] == agent_id)


async def test_a_local_schedules_first_run_adds_no_sweep(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    made = await client.post(
        "/v1/scheduled-tasks",
        json={
            "name": "Hourly questions.md answers",
            "prompt": "Read questions.md in the scratch repo and answer what's new there.",
            "rrule": "FREQ=HOURLY",
            "agent_id": _harness_agent(db_uri),
            "timezone": "America/Los_Angeles",
            "omni_agent_id": agent_id,
        },
        headers=AS_ALICE,
    )
    assert made.status_code == 200, made.text

    _finish_run(app, db_uri, made.json()["id"], "OUTCOME: Answered 2 questions.")

    assert await _automation_names(client, agent_id) == ["Hourly questions.md answers"]


async def test_a_watchs_runs_add_no_sweep_it_wasnt_asked_for(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    watch = await _watch(client, db_uri, agent_id)

    _finish_run(app, db_uri, watch, NOTHING_NEW)
    _finish_run(app, db_uri, watch, NOTHING_NEW)

    assert await _automation_names(client, agent_id) == ["Weekday Slack watch"]


async def test_a_sweep_asked_for_stays_the_boards_only_one(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    await make_sweep(client, db_uri, agent_id)
    watch = await _watch(client, db_uri, agent_id)

    _finish_run(app, db_uri, watch, NOTHING_NEW)

    (sweep,) = await _sweeps(client, agent_id)
    assert sweep["rrule"] == SWEEP_RRULE and sweep["session_mode"] == "new", sweep
    stored = SqlAlchemyScheduledTaskStore(db_uri).get(sweep["id"])
    assert stored is not None and stored.user_id == ALICE and stored.max_cost_usd == 1.0


async def test_a_deleted_sweep_stays_deleted(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    watch = await _watch(client, db_uri, agent_id)
    sweep_id = await make_sweep(client, db_uri, agent_id)

    deleted = await client.delete(f"/v1/scheduled-tasks/{sweep_id}", headers=AS_ALICE)
    assert deleted.status_code == 200, deleted.text
    SqlAlchemyScheduledTaskStore(db_uri).purge_deleted_tasks()
    _finish_run(app, db_uri, watch, NOTHING_NEW)

    assert await _sweeps(client, agent_id) == []


async def test_a_managers_watch_adds_no_sweep_as_the_owner(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, BOB, LEVEL_MANAGE, actor=ALICE)
    watch = await _watch(client, db_uri, agent_id, headers=AS_BOB)

    _finish_run(app, db_uri, watch, NOTHING_NEW)

    assert await _sweeps(client, agent_id) == []


async def test_a_github_or_calendar_item_from_the_sweep_is_routed_and_starts_no_run(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    """The back office's worker does a task the sweep files, so the item starts no run here;
    the item's link is handled so a later sweep skips it."""
    agent_id = _agent(db_uri)
    sweep = app.state.scheduled_task_store.get(await make_sweep(client, db_uri, agent_id))
    assert sweep is not None
    assert SWEEP_LINE in agent_run_brief(sweep)

    reply = (
        "Two new items.\n"
        "MATCH: https://github.com/example-org/widgets/pull/4417 review requested\n"
        "MATCH: Uploader design review invite, waiting on a reply"
    )
    requested: list[str] = []
    install_match_run_requester(lambda _task, key: requested.append(key))
    try:
        run_id = _finish_run(app, db_uri, sweep.id, reply)
    finally:
        install_match_run_requester(None)
    run = SqlAlchemyScheduledTaskStore(db_uri).get_run(run_id)
    assert run is not None and run.conversation_id is not None
    conversations = SqlAlchemyConversationStore(db_uri)
    assert requested == []
    keys = tuple(match_label_key(run.id, index) for index in (0, 1))
    labels = conversations.get_labels(run.conversation_id, keys)
    assert [labels[key] for key in keys] == [
        "https://github.com/example-org/widgets/pull/4417 review requested",
        "Uploader design review invite, waiting on a reply",
    ]
    routed = tuple(match_routed_label_key(run.id, index) for index in (0, 1))
    assert set(conversations.get_labels(run.conversation_id, routed)) == set(routed)
    handled = conversations.get_labels(run.conversation_id, handled_label_keys(run.id))
    assert list(handled.values()) == ["https://github.com/example-org/widgets/pull/4417"]


async def test_a_sweep_the_agent_made_and_the_person_deleted_isnt_added_back(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    made = await client.post(
        "/v1/scheduled-tasks",
        json={
            "name": SWEEP_AUTOMATION_NAME,
            "prompt": "Sweep my sources for new work.",
            "rrule": SWEEP_RRULE,
            "agent_id": _harness_agent(db_uri),
            "timezone": "UTC",
            "omni_agent_id": agent_id,
        },
        headers=AS_ALICE,
    )
    assert made.status_code == 200, made.text
    watch = await _watch(client, db_uri, agent_id)
    # Deleted before any of the board's runs finished.
    deleted = await client.delete(f"/v1/scheduled-tasks/{made.json()['id']}", headers=AS_ALICE)
    assert deleted.status_code == 200, deleted.text

    _finish_run(app, db_uri, watch, NOTHING_NEW)

    assert await _sweeps(client, agent_id) == []


async def test_a_deleted_agent_gets_no_sweep(
    app: FastAPI, client: httpx.AsyncClient, db_uri: str
) -> None:
    agent_id = _agent(db_uri)
    watch = await _watch(client, db_uri, agent_id)
    projects = SqlAlchemyProjectStore(db_uri)
    project = projects.get(agent_id, user_id=ALICE)
    assert project is not None
    # Deleted while the run's reply was awaited: the run still holds the live agent.
    live = read_agent_project(app.state.factory, agent_id, owner=ALICE)
    block = {**project.config["omni_agent"], "deleted": {"at": 1}}
    projects.update(agent_id, user_id=ALICE, config={**project.config, "omni_agent": block})
    tasks = SqlAlchemyScheduledTaskStore(db_uri)
    run_id = uuid.uuid4().hex
    conversations = SqlAlchemyConversationStore(db_uri)
    conversation = conversations.create_conversation(title="automation run")
    conversations.append(
        conversation.id,
        [
            NewConversationItem(
                type="message",
                response_id="turn",
                data=MessageData(
                    role="assistant",
                    agent="triage",
                    content=[{"type": "output_text", "text": NOTHING_NEW}],
                ),
            )
        ],
    )
    tasks.create_run(
        run_id, watch, "succeeded", scheduled_at=1, conversation_id=conversation.id, finished_at=2
    )
    task, run = tasks.get(watch), tasks.get_run(run_id)
    assert task is not None and run is not None and live is not None
    resolve_run_outcome(
        task=task,
        run=run,
        conversation_store=conversations,
        factory=app.state.factory,
        project=live,
        task_store=tasks,
    )

    assert await _sweeps(client, agent_id) == []
