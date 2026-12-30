"""A message that starts a turn reopens an archived chat, whoever sends it.

Covers ``POST /v1/sessions/{id}/events`` on an archived session: the message goes
through the Undo unarchive before its turn is admitted, so the turn's tool routes
see a live chat. No runner is bound in these tests, so the assertions stop before
turn dispatch and check the stored archive flag. A post refused before its turn
leaves the chat archived.
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.helpers import create_test_session

pytestmark = pytest.mark.asyncio

_MESSAGE = {
    "type": "message",
    "data": {"role": "user", "content": [{"type": "input_text", "text": "hello again"}]},
}


async def _archived_chat(client: httpx.AsyncClient) -> str:
    session = await create_test_session(client, name="archived-person-message")
    patch = await client.patch(f"/v1/sessions/{session['id']}", json={"archived": True})
    assert patch.status_code == 200, patch.text
    return session["id"]


async def test_person_message_unarchives_the_chat(client: httpx.AsyncClient) -> None:
    """The owner's message reopens the chat before its turn is admitted."""
    session_id = await _archived_chat(client)

    response = await client.post(f"/v1/sessions/{session_id}/events", json=_MESSAGE)

    assert response.status_code != 403, response.text
    assert "archived" not in response.text
    session = await client.get(f"/v1/sessions/{session_id}")
    assert session.json()["archived"] is False


async def test_agent_message_also_reopens_the_chat(client: httpx.AsyncClient, db_uri: str) -> None:
    """An agent's reply, such as a hand-off's result, reopens it the same way."""
    session_id = await _archived_chat(client)
    store = SqlAlchemyConversationStore(db_uri)
    token = uuid.uuid4().hex
    source = store.create_conversation()
    store.set_runner_id(source.id, token_bound_runner_id(token))
    headers = {ORCHESTRATION_SOURCE_HEADER: source.id, RUNNER_TUNNEL_TOKEN_HEADER: token}

    response = await client.post(
        f"/v1/sessions/{session_id}/events", json=_MESSAGE, headers=headers
    )

    assert response.status_code != 403, response.text
    assert "archived" not in response.text
    session = await client.get(f"/v1/sessions/{session_id}")
    assert session.json()["archived"] is False


async def test_refused_message_leaves_the_chat_archived(client: httpx.AsyncClient) -> None:
    """A message refused before its turn starts doesn't reopen the chat."""
    session_id = await _archived_chat(client)
    reserved = {**_MESSAGE, "data": {**_MESSAGE["data"], "origin": FAILURE_WATCH_ORIGIN}}

    response = await client.post(f"/v1/sessions/{session_id}/events", json=reserved)

    assert response.status_code == 403, response.text
    session = await client.get(f"/v1/sessions/{session_id}")
    assert session.json()["archived"] is True
