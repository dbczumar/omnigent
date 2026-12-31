"""A person's chat says one line naming the agent it passed a message to, before any answer.

Runs the runner's real ``sys_session_message`` send through the real server app: the
chat's line comes back with the send, and the agent's answer arrives later as its own
message in the chat.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from omnigent.entities import MessageData, NewConversationItem
from omnigent.omni_agents.guidance import AGENT_LIST_TOOL_NAME
from omnigent.omni_agents.scope import RELAY_NEXT
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runner.session_message import execute_message_tool
from omnigent.server.omni_agents import OmniAgentService
from omnigent.server.startup_inputs import STARTUP_LABEL
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_list import _acting_as
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

ANSWER = "The split is in: three files, one per chapter."


def _inputs(db_uri: str, session_id: str) -> list[str]:
    """What *session_id* has been sent and holds for its launch, oldest first."""
    pending = SqlAlchemyConversationStore(db_uri).list_pending_inputs(session_id)
    return [json.dumps(item.data.model_dump(mode="json")) for item in pending]


async def test_the_chat_names_the_agent_at_once_and_the_answer_follows_on_its_own(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        OmniAgentService(SqlAlchemyProjectStore(db_uri)).create(ALICE, name="Research Notes")
        chat = _session(db_uri, omni_id, ALICE)
        failed, found = await _call(client, chat, AGENT_LIST_TOOL_NAME, name="research notes")
        assert not failed, found
        thread_id = found["data"][0]["session_id"]
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        thread = _acting_as(db_uri, thread_id, ALICE)
        # Both sessions are starting, so what they're sent waits for their launch.
        conversations = SqlAlchemyConversationStore(db_uri)
        for session_id in (chat_id, thread_id):
            conversations.set_labels(session_id, {STARTUP_LABEL: "pending"})

        # The chat's runner sends the person's question as the tool does in a turn.
        runner = httpx.AsyncClient(
            transport=client._transport, base_url=client.base_url, headers=chat
        )
        try:
            output = await execute_message_tool(
                {"session_id": thread_id, "message": "Split the notes into one file per chapter"},
                runner,
                chat_id,
            )
        finally:
            await runner.aclose()
        sent = json.loads(output)
        assert sent.get("queued") is True, sent

        # The send returns the chat's first line while the agent hasn't answered yet.
        assert not any(ANSWER in text for text in _inputs(db_uri, chat_id))
        line = sent.get("reply")
        assert isinstance(line, str), sent
        assert "Research Notes" in line and "\n" not in line, line
        # The send also says to end the turn on that line, so the chat doesn't hold its turn
        # open polling for an answer that arrives as its own message.
        assert sent.get("next") == RELAY_NEXT, sent

        # The thread's launch delivers the message, and the agent answers it later, as its
        # own message in the chat.
        [held] = conversations.list_pending_inputs(thread_id)
        delivered = held.data.content[0]["text"]
        assert delivered.startswith(f"[Message from session {chat_id}]"), delivered
        conversations.append(
            thread_id,
            [
                NewConversationItem(
                    response_id="delivered",
                    type="message",
                    data=MessageData(
                        role="user", content=[{"type": "input_text", "text": delivered}]
                    ),
                )
            ],
        )
        answered = await client.post(
            f"/v1/sessions/{chat_id}/events",
            headers=thread,
            json={"type": "session_message", "data": {"message": ANSWER}},
        )
        assert answered.status_code == 202, answered.text
        # Answering the chat isn't passing anything on, so it gets no line of its own.
        assert "Passed to" not in answered.text, answered.text
        assert "next" not in answered.json(), answered.text
        answers = [text for text in _inputs(db_uri, chat_id) if ANSWER in text]
        assert len(answers) == 1, _inputs(db_uri, chat_id)
        assert line not in answers[0]
    finally:
        for undo in unregister:
            undo()
