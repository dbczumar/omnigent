"""Only the server makes a session a person's chat with an agent.

Runs through the real server app. The forward path marks a person's turn in their agent
chat by the agent-thread label, without reading the project, so a client must not be able
to put that label on any other session, at creation or afterwards.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.turn_source import person_started
from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    NATIVE_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_person_automations import _forward, _mark

pytestmark = pytest.mark.asyncio


async def _agent_project(client: Any) -> str:
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    return str(created.json()["project_id"])


async def _create(client: Any, project_id: str, labels: dict[str, str]) -> str:
    created = await client.post(
        "/v1/sessions",
        json={"project_id": project_id, "agent_id": NATIVE_AGENT_ID, "labels": labels},
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def _counts_as_agent_chat(client: Any, db_uri: str, session_id: str) -> bool:
    """Whether a person's message in *session_id* is marked as their agent-chat turn."""
    await _forward(client, db_uri, session_id, person=True)
    return person_started(_mark(SqlAlchemyConversationStore(db_uri), session_id))


async def test_the_agents_own_chat_keeps_its_label(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id = await _agent_project(client)
    chat = await _create(client, project_id, {THREAD_LABEL_KEY: project_id})
    store = SqlAlchemyConversationStore(db_uri)
    assert store.get_labels(chat, (THREAD_LABEL_KEY,)) == {THREAD_LABEL_KEY: project_id}
    assert await _counts_as_agent_chat(client, db_uri, chat)


@pytest.mark.parametrize("case", ["ordinary project", "another value", "spelling"])
async def test_a_create_cannot_seed_the_label_off_its_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
    case: str,
) -> None:
    client = client_for("factory")
    if case == "ordinary project":
        created = await client.post("/v1/projects", json={"name": "Notes"}, headers=HEADERS)
        assert created.status_code in (200, 201), created.text
        project_id = str(created.json()["id"])
        labels = {THREAD_LABEL_KEY: project_id}
    else:
        project_id = await _agent_project(client)
        labels = (
            {THREAD_LABEL_KEY: "another-agent"}
            if case == "another value"
            else {THREAD_LABEL_KEY.upper(): project_id}
        )
    session = await _create(client, project_id, labels)
    stored = SqlAlchemyConversationStore(db_uri).get_conversation(session)
    assert stored is not None
    assert not any(key.casefold() == THREAD_LABEL_KEY for key in stored.labels)
    assert not await _counts_as_agent_chat(client, db_uri, session)


@pytest.mark.parametrize("key", [THREAD_LABEL_KEY, THREAD_LABEL_KEY.upper()])
async def test_an_update_cannot_set_the_label(
    client_for: Any,  # noqa: F811
    db_uri: str,
    key: str,
) -> None:
    client = client_for("factory")
    project_id = await _agent_project(client)
    session = await _create(client, project_id, {})
    patched = await client.patch(
        f"/v1/sessions/{session}", json={"labels": {key: project_id}}, headers=HEADERS
    )
    assert patched.status_code == 400, patched.text
    stored = SqlAlchemyConversationStore(db_uri).get_conversation(session)
    assert stored is not None
    assert not any(label.casefold() == THREAD_LABEL_KEY for label in stored.labels)
    assert not await _counts_as_agent_chat(client, db_uri, session)


async def test_an_agent_chat_can_still_update_its_other_labels(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id = await _agent_project(client)
    chat = await _create(client, project_id, {THREAD_LABEL_KEY: project_id})
    patched = await client.patch(
        f"/v1/sessions/{chat}", json={"labels": {"pinned": "1"}}, headers=HEADERS
    )
    assert patched.status_code == 200, patched.text
    store = SqlAlchemyConversationStore(db_uri)
    assert store.get_labels(chat, (THREAD_LABEL_KEY,)) == {THREAD_LABEL_KEY: project_id}
    assert await _counts_as_agent_chat(client, db_uri, chat)
