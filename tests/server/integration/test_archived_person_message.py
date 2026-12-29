"""A person's message reopens an archived chat; agent-origin traffic does not.

Covers ``POST /v1/sessions/{id}/events`` on an archived session. The owner's
message goes through the Undo unarchive before the turn is admitted, and a
turn-starting message from a runner-bound agent source is refused while the
chat stays archived. No runner is bound in these tests, so the assertions stop
before turn dispatch and check the stored archive flag.
"""

from __future__ import annotations

import uuid

import httpx
import pytest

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

    assert "archived" not in response.text
    session = await client.get(f"/v1/sessions/{session_id}")
    assert session.json()["archived"] is False


async def test_agent_origin_message_to_archived_chat_stays_refused(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    """A turn-starting message from a runner-bound agent does not reopen an archived chat."""
    session_id = await _archived_chat(client)
    store = SqlAlchemyConversationStore(db_uri)
    token = uuid.uuid4().hex
    source = store.create_conversation()
    store.set_runner_id(source.id, token_bound_runner_id(token))
    headers = {ORCHESTRATION_SOURCE_HEADER: source.id, RUNNER_TUNNEL_TOKEN_HEADER: token}

    response = await client.post(
        f"/v1/sessions/{session_id}/events", json=_MESSAGE, headers=headers
    )

    assert response.status_code == 403, response.text
    assert "archived" in response.text
    session = await client.get(f"/v1/sessions/{session_id}")
    assert session.json()["archived"] is True
