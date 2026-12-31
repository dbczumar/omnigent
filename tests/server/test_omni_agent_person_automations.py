"""A person's own request in their chat with an agent makes the automation without a card.

Runs through the real server app. The server marks a turn that a person's own message
started in their chat with an Omni Agent, and the native tool hook's policy check lets that
turn create, change or delete an automation without the review card. A turn anything else
started (an automation run, another agent's message, a notification) keeps the card, and
so does a Factory role session or a helper on the same agent.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server import session_live_state
from omnigent.server.omni_agents import TASK_CHAT_LABEL_KEY, THREAD_LABEL_KEY
from omnigent.server.routes._sessions.common import _TURN_PERSON_STARTED_LABEL
from omnigent.server.routes._sessions.helpers import _publish_status
from omnigent.server.routes._sessions.orchestration import _forward_event_to_runner
from omnigent.server.schemas import SessionEventInput
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.turn_source import person_started
from tests.server.helpers import policy_tool_call_request
from tests.server.integration.test_sessions_policy_evaluate import _drain_elicitation_id
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_scope import _session, _shared_agent
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

_CREATE = {
    "name": "Weekly status",
    "prompt": "Summarize this week's open tasks.",
    "permission_mode": None,
    "rrule": "FREQ=WEEKLY;BYDAY=MO;BYHOUR=9",
}


async def _forward(client: Any, db_uri: str, session_id: str, *, person: bool) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    conversation = store.get_conversation(session_id)
    assert conversation is not None
    async with httpx.AsyncClient(
        base_url="http://runner",
        transport=httpx.MockTransport(lambda request: httpx.Response(202, json={"queued": True})),
    ) as runner:
        await _forward_event_to_runner(
            session_id,
            conversation,
            SessionEventInput(
                type="message",
                data={
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Every Monday, send me a status."}],
                },
            ),
            store,
            runner,
            created_by=ALICE,
            user_authored=person,
            factory=client._transport.app.state.factory,
        )


async def _verdict(client: Any, session: dict[str, str], tool: str, arguments: dict) -> str:
    """The hook's verdict, or ``"ASK"`` when it parked on a card (which this declines)."""
    session_id = session[ORCHESTRATION_SOURCE_HEADER]
    card = asyncio.create_task(_drain_elicitation_id(session_id))
    await asyncio.sleep(0.05)
    evaluate = asyncio.create_task(
        client.post(
            f"/v1/sessions/{session_id}/policies/evaluate",
            json=policy_tool_call_request(tool, arguments),
            headers=session,
        )
    )
    done, _ = await asyncio.wait({card, evaluate}, return_when=asyncio.FIRST_COMPLETED)
    if card in done:
        declined = await client.post(
            f"/v1/sessions/{session_id}/elicitations/{card.result()}/resolve",
            json={"action": "decline"},
            headers={"X-Forwarded-Email": ALICE},
        )
        assert declined.status_code == 202, declined.text
        await evaluate
        return "ASK"
    card.cancel()
    response = evaluate.result()
    assert response.status_code == 200, response.text
    return str(response.json()["result"]).removeprefix("POLICY_ACTION_")


def _agent_chat(db_uri: str, project_id: str, owner: str, *, task: bool = False) -> dict[str, str]:
    """*owner*'s chat with the agent on *project_id*, labelled as the agent's chats are.

    :param task: Make it the owner's chat about one of the agent's tasks, not the thread.
    """
    chat = _session(db_uri, project_id, owner)
    label = {TASK_CHAT_LABEL_KEY: "ticket-1"} if task else {THREAD_LABEL_KEY: project_id}
    SqlAlchemyConversationStore(db_uri).set_labels(chat[ORCHESTRATION_SOURCE_HEADER], label)
    return chat


def _mark(store: SqlAlchemyConversationStore, session_id: str) -> str | None:
    return store.get_labels(session_id, (_TURN_PERSON_STARTED_LABEL,)).get(
        _TURN_PERSON_STARTED_LABEL
    )


def _end_turn(session_id: str) -> None:
    """Publish the running-to-idle edge a finished turn sends, and let its writes land."""
    _publish_status(session_id, "running")
    _publish_status(session_id, "idle")
    session_live_state._executor.submit(lambda: None).result()


def _native(db_uri: str, session_id: str) -> None:
    """Make *session_id* a Claude Code session in its default mode, which asks."""
    SqlAlchemyConversationStore(db_uri).update_conversation(
        session_id, harness_override="claude-native"
    )


@pytest.mark.parametrize("task", [False, True], ids=["thread", "task-chat"])
async def test_a_persons_request_in_their_agent_chat_skips_the_automation_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
    task: bool,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE, task=task)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        store = SqlAlchemyConversationStore(db_uri)

        # Before anyone has written, the card shows.
        assert await _verdict(client, chat, "sys_scheduled_task_create", _CREATE) == ("ASK")

        await _forward(client, db_uri, chat_id, person=True)
        assert person_started(_mark(store, chat_id))
        for tool, arguments in [
            ("sys_scheduled_task_create", _CREATE),
            (
                "sys_scheduled_task_update",
                {"scheduled_task_id": "st_1", "rrule": "FREQ=DAILY", "permission_mode": None},
            ),
            ("sys_scheduled_task_delete", {"scheduled_task_id": "st_1"}),
        ]:
            assert await _verdict(client, chat, tool, arguments) == "ALLOW", tool
        # Runs that would skip approval still ask, even when the person asked.
        assert (
            await _verdict(
                client,
                chat,
                "sys_scheduled_task_create",
                {**_CREATE, "permission_mode": "bypassPermissions"},
            )
            == "ASK"
        )
        # A malformed change is refused.
        assert (
            await _verdict(client, chat, "sys_scheduled_task_create", {**_CREATE, "prompt": " "})
            == "DENY"
        )

        # Anything else that reaches the chat, even mid-turn, brings the card back.
        await _forward(client, db_uri, chat_id, person=False)
        assert await _verdict(client, chat, "sys_scheduled_task_create", _CREATE) == ("ASK")
    finally:
        for undo in unregister:
            undo()


async def test_a_persons_message_cannot_claim_a_turn_something_else_started(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, chat_id)
        store = SqlAlchemyConversationStore(db_uri)

        # An automation's input went first; the runner hasn't reported it running yet,
        # so the person's message joins that turn rather than starting one.
        await _forward(client, db_uri, chat_id, person=False)
        await _forward(client, db_uri, chat_id, person=True)
        assert not person_started(_mark(store, chat_id))
        assert await _verdict(client, chat, "sys_scheduled_task_create", _CREATE) == ("ASK")

        # Once that turn ends, the person's next message starts a turn of their own.
        _end_turn(chat_id)
        assert _mark(store, chat_id) == "other"
        await _forward(client, db_uri, chat_id, person=True)
        assert await _verdict(client, chat, "sys_scheduled_task_create", _CREATE) == ("ALLOW")

        # The person's turn ending clears the mark, so a turn the harness starts on
        # its own afterwards (a background task's notice) asks again.
        _end_turn(chat_id)
        assert _mark(store, chat_id) == "other"
        assert await _verdict(client, chat, "sys_scheduled_task_create", _CREATE) == ("ASK")
    finally:
        for undo in unregister:
            undo()


@pytest.mark.parametrize("thread", [None, "another-agent"])
async def test_a_session_that_isnt_the_agents_chat_keeps_the_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
    thread: str | None,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        session = _session(db_uri, project_id, ALICE)
        session_id = session[ORCHESTRATION_SOURCE_HEADER]
        if thread is not None:
            SqlAlchemyConversationStore(db_uri).set_labels(session_id, {THREAD_LABEL_KEY: thread})
        _native(db_uri, session_id)
        await _forward(client, db_uri, session_id, person=True)
        assert _mark(SqlAlchemyConversationStore(db_uri), session_id) is None
        assert await _verdict(client, session, "sys_scheduled_task_create", _CREATE) == "ASK"
    finally:
        for undo in unregister:
            undo()


@pytest.mark.parametrize("kind", ["role", "helper"])
async def test_a_role_or_helper_session_on_the_agent_keeps_the_card(
    client_for: Any,  # noqa: F811
    db_uri: str,
    kind: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        session = (
            _session(db_uri, project_id, ALICE, role=True)
            if kind == "role"
            else _session(db_uri, project_id, ALICE, parent=chat[ORCHESTRATION_SOURCE_HEADER])
        )
        session_id = session[ORCHESTRATION_SOURCE_HEADER]
        _native(db_uri, session_id)
        await _forward(client, db_uri, session_id, person=True)
        assert (
            SqlAlchemyConversationStore(db_uri).get_labels(
                session_id, (_TURN_PERSON_STARTED_LABEL,)
            )
            == {}
        )
        assert await _verdict(client, session, "sys_scheduled_task_create", _CREATE) != ("ALLOW")
    finally:
        for undo in unregister:
            undo()


async def test_a_client_cannot_mark_its_own_turn_as_a_persons(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        chat = _agent_chat(db_uri, project_id, ALICE)
        response = await client.patch(
            f"/v1/sessions/{chat[ORCHESTRATION_SOURCE_HEADER]}",
            json={"labels": {_TURN_PERSON_STARTED_LABEL: "person"}},
            headers={"X-Forwarded-Email": ALICE},
        )
        assert response.status_code in (400, 422), response.text
        assert _TURN_PERSON_STARTED_LABEL in response.text
    finally:
        for undo in unregister:
            undo()


async def test_bundles_and_policies_cannot_write_the_mark() -> None:
    from omnigent.errors import OmnigentError
    from omnigent.policy_label_guard import reject_policy_label_writes

    with pytest.raises(OmnigentError, match="server-internal"):
        reject_policy_label_writes([_TURN_PERSON_STARTED_LABEL])
