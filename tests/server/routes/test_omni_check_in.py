"""Omni's daily check-in follows its owner's thread, through the real thread routes."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from omnigent.omni_agents.check_in import (
    CHECK_IN_PROMPT,
    CHECK_IN_RRULE,
    check_in_task_id,
)
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.auth import LEVEL_OWNER, UnifiedAuthProvider
from omnigent.server.scheduled.fire import check_continued_session
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore

ALICE = "alice@example.com"
AS_ALICE = {"X-Forwarded-Email": ALICE, "X-Omnigent-Timezone": "America/New_York"}


@pytest.fixture()
def conversations(db_uri: str) -> SqlAlchemyConversationStore:
    return SqlAlchemyConversationStore(db_uri)


@pytest.fixture()
def app(
    runtime_init: None, db_uri: str, tmp_path: Path, conversations: SqlAlchemyConversationStore
) -> FastAPI:
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    return create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=conversations,
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
        auth_provider=UnifiedAuthProvider(source="header", local_single_user=False),
        permission_store=SqlAlchemyPermissionStore(db_uri),
        scheduled_task_store=SqlAlchemyScheduledTaskStore(db_uri),
    )


@pytest_asyncio.fixture()
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _chat(
    app: FastAPI, conversations: SqlAlchemyConversationStore, db_uri: str, project_id: str
) -> str:
    """Alice's chat on Omni's project, running a stored agent, as the composer leaves it."""
    agent_id = uuid.uuid4().hex
    SqlAlchemyAgentStore(db_uri).create(
        agent_id=agent_id, name=f"omni-chat-{agent_id}", bundle_location=f"{agent_id}/bundle"
    )
    conversation = conversations.create_conversation(project_id=project_id, agent_id=agent_id)
    app.state.permission_store.grant(ALICE, conversation.id, LEVEL_OWNER)
    return conversation.id


async def test_the_check_in_runs_in_the_owners_thread_and_follows_it(
    app: FastAPI,
    client: httpx.AsyncClient,
    db_uri: str,
    conversations: SqlAlchemyConversationStore,
) -> None:
    """Guards the daily check-in reaching the owner's chat: set up on the thread's
    claim, continuable there by the fire path, moved to a new thread after a reset."""
    omni = (await client.get("/v1/omni-agents/omni", headers=AS_ALICE)).json()
    url = f"/v1/omni-agents/{omni['id']}/thread"
    store = app.state.scheduled_task_store
    assert (await client.get(url, headers=AS_ALICE)).json()["conversation_id"] is None
    assert store.get(check_in_task_id(ALICE)) is None

    first = _chat(app, conversations, db_uri, omni["id"])
    claimed = await client.put(url, json={"conversation_id": first}, headers=AS_ALICE)
    assert claimed.status_code == 200, claimed.text
    task = store.get(check_in_task_id(ALICE))
    assert task is not None
    assert (task.prompt, task.rrule, task.timezone) == (
        CHECK_IN_PROMPT,
        CHECK_IN_RRULE,
        "America/New_York",
    )
    assert (task.user_id, task.session_mode, task.session_id) == (ALICE, "continue", first)
    # Not aimed at the agent's project: that would tell the run to stay out of the chat.
    assert task.project_id is None
    conversation = conversations.get_conversation(first)
    problem = check_continued_session(
        task, conversation, host_store=None, permission_store=app.state.permission_store
    )
    assert problem is None

    # Opening the chat again changes nothing.
    await client.get(url, headers=AS_ALICE)
    assert store.get(task.id).updated_at == task.updated_at

    # A reset archives the thread; the next one takes the check-in with it.
    assert (await client.post("/v1/omni-agents/omni/reset", headers=AS_ALICE)).status_code == 200
    second = _chat(app, conversations, db_uri, omni["id"])
    await client.put(url, json={"conversation_id": second}, headers=AS_ALICE)
    moved = store.get(task.id)
    assert moved.session_id == second
    assert moved.agent_id == conversations.get_conversation(second).agent_id


async def test_a_deleted_check_in_stays_deleted(
    app: FastAPI,
    client: httpx.AsyncClient,
    db_uri: str,
    conversations: SqlAlchemyConversationStore,
) -> None:
    """Guards the owner's choice: deleting the check-in, which purges its row, isn't
    undone by the next open of the same thread."""
    omni = (await client.get("/v1/omni-agents/omni", headers=AS_ALICE)).json()
    url = f"/v1/omni-agents/{omni['id']}/thread"
    thread = _chat(app, conversations, db_uri, omni["id"])
    await client.put(url, json={"conversation_id": thread}, headers=AS_ALICE)
    store = app.state.scheduled_task_store
    task_id = check_in_task_id(ALICE)
    assert store.delete(task_id)
    assert store.get(task_id) is None

    await client.get(url, headers=AS_ALICE)
    assert store.get(task_id) is None


async def test_the_check_in_follows_a_harness_switch_in_place(
    app: FastAPI,
    client: httpx.AsyncClient,
    db_uri: str,
    conversations: SqlAlchemyConversationStore,
) -> None:
    """Guards every weekday run failing as "a different agent" after the thread's
    harness is switched under the same id."""
    omni = (await client.get("/v1/omni-agents/omni", headers=AS_ALICE)).json()
    url = f"/v1/omni-agents/{omni['id']}/thread"
    thread = _chat(app, conversations, db_uri, omni["id"])
    await client.put(url, json={"conversation_id": thread}, headers=AS_ALICE)
    other = _chat(app, conversations, db_uri, omni["id"])
    switched_to = conversations.get_conversation(other).agent_id
    conversations.switch_conversation_harness(
        thread,
        target_agent_id=switched_to,
        copy_model_settings=False,
        carry_history_into_native=False,
        presentation_labels={},
    )

    await client.get(url, headers=AS_ALICE)
    task = app.state.scheduled_task_store.get(check_in_task_id(ALICE))
    assert task.agent_id == switched_to
    problem = check_continued_session(
        task,
        conversations.get_conversation(thread),
        host_store=None,
        permission_store=app.state.permission_store,
    )
    assert problem is None


async def test_a_new_check_in_is_armed_on_the_event_loop(
    app: FastAPI,
    client: httpx.AsyncClient,
    db_uri: str,
    conversations: SqlAlchemyConversationStore,
) -> None:
    """Guards the legacy timers: a timer armed off the event loop never fires."""
    armed: list[str] = []

    class _Timers:
        def add(self, task: Any) -> None:
            asyncio.get_running_loop()  # The real scheduler's call_later needs it.
            armed.append(task.id)

    app.state.scheduled_task_dispatch_enabled = False
    app.state.scheduled_task_scheduler = _Timers()
    omni = (await client.get("/v1/omni-agents/omni", headers=AS_ALICE)).json()
    url = f"/v1/omni-agents/{omni['id']}/thread"
    thread = _chat(app, conversations, db_uri, omni["id"])
    await client.put(url, json={"conversation_id": thread}, headers=AS_ALICE)
    await client.get(url, headers=AS_ALICE)
    assert armed == [check_in_task_id(ALICE)]
