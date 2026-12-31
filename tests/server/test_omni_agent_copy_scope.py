"""An agent made from another agent's instructions keeps its work on its own board.

Through the real server app: a person makes a new agent whose instructions name the owner's
real Builder agent. When the copy holds a task and its back office picks Builder, the task
asks its person instead, once, and nothing lands or asks on Builder's board. A person's
Allow records the link, so the next pick passes with no ask; Don't allow refuses it for good.
A Lead with no task to ask on is refused, unless a person named Builder in the turn's message.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL, label_values
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.agent_use_asks import AGENT_USE_ASK_LABEL, ALLOW, DONT_ALLOW
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, AGENT_USE_TOOL_NAME
from omnigent.omni_agents.tools import USE_ASKED, USE_DECLINED, USE_NOT_LINKED
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.turn_source import TURN_PERSON_STARTED_LABEL_KEY, pending_mark, person_mark
from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_back_office import _activated, _stop
from tests.server.test_omni_reusable_specialist import (
    _listed,
    _office_on_task,
    _readers,
    _role_session,
)

pytestmark = pytest.mark.asyncio

BUILDER = "Builder"
COPIED_INSTRUCTIONS = (
    "You run the owner's agent team. Hand any agent-building work to Builder: file it on "
    "Builder's board and ask the owner there when something needs their call."
)


def _said(db_uri: str, session: dict[str, str], text: str, mark: str) -> None:
    """*text* typed in the session, with the turn mark the server writes for its input."""
    store = SqlAlchemyConversationStore(db_uri)
    session_id = session[ORCHESTRATION_SOURCE_HEADER]
    store.append(
        session_id,
        [
            NewConversationItem(
                type="message",
                response_id=f"turn-{uuid.uuid4().hex}",
                data=MessageData(
                    role="user",
                    content=[{"type": "input_text", "text": text}],
                    user_authored=True,
                ),
            )
        ],
    )
    store.set_labels(session_id, {TURN_PERSON_STARTED_LABEL_KEY: mark})


def _tickets(db_uri: str, project_id: str) -> list[Any]:
    return list(SqlAlchemyProjectTicketStore(db_uri).list_tickets(project_id, limit=50).items)


def _asks(db_uri: str, project_id: str, ticket_id: str) -> list[dict[str, Any]]:
    events = SqlAlchemyProjectTicketStore(db_uri).list_events(project_id, ticket_id, limit=200)
    return [event.payload for event in events.items if event.kind == "ask"]


def _labels(db_uri: str, project_id: str, ticket_id: str) -> dict[str, str]:
    ticket = SqlAlchemyProjectTicketStore(db_uri).get_ticket(project_id, ticket_id)
    assert ticket is not None
    return label_values(ticket.labels)


async def _copy(client: Any, name: str) -> str:
    """A person-made agent whose instructions name Builder, activated."""
    created = await client.post(
        "/v1/omni-agents",
        headers=HEADERS,
        json={"name": name, "instructions": COPIED_INSTRUCTIONS},
    )
    assert created.status_code == 200, created.text
    copy_id = str(created.json()["id"])
    activated = await client.post(f"/v1/omni-agents/{copy_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    return copy_id


async def _answer(client: Any, project_id: str, ticket_id: str, text: str) -> None:
    answered = await client.post(
        f"/v1/projects/{project_id}/tickets/{ticket_id}/comments",
        json={"text": text},
        headers=HEADERS,
    )
    assert answered.status_code == 200, answered.text


async def test_a_copy_holding_a_task_asks_on_its_own_board_before_using_builder(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, workers, _turns, stops = await _activated(client, db_uri)
    try:
        failed, builder = await _call(
            client, _agent_in(db_uri, omni_id), AGENT_CREATE_TOOL_NAME, name=BUILDER
        )
        assert not failed, builder
        builder_id = builder["id"]
        copy_id = await _copy(client, "Omni copy")
        office, task = await _office_on_task(
            client, db_uri, workers, copy_id, "Build an agent for release notes"
        )
        assert (await _listed(client, office))[BUILDER]["can_file"] is False

        # Picking Builder asks on the copy's own task instead, once.
        for _ in range(2):
            failed, receipt = await _call(client, office, AGENT_USE_TOOL_NAME, agent_id=builder_id)
            assert not failed, receipt
            assert receipt["can_file"] is False and receipt["asked"] is True
            assert receipt["note"] == USE_ASKED.format(name=BUILDER, tool=AGENT_USE_TOOL_NAME)
        asks = _asks(db_uri, copy_id, task["id"])
        assert len(asks) == 1, asks
        assert asks[0]["options"] == [ALLOW, DONT_ALLOW]
        assert asks[0]["question"].startswith(f"Let Omni copy hand work to {BUILDER}?")
        labels = _labels(db_uri, copy_id, task["id"])
        assert labels[AGENT_USE_ASK_LABEL] == builder_id and NEEDS_HUMAN_LABEL in labels
        failed, refused = await _call(
            client,
            office,
            "project_ticket_file",
            project_id=builder_id,
            title="Build an agent for release notes",
        )
        assert failed, refused
        # Nothing reached Builder: no link, no ticket, so no ask there either.
        assert _readers(db_uri, builder_id) == [omni_id]
        assert _tickets(db_uri, builder_id) == []
        assert task["id"] in {ticket.id for ticket in _tickets(db_uri, copy_id)}

        # The person allows it: the next pick records the link, and later ones ask nothing.
        # As the ticket panel's one-click choice posts it.
        await _answer(client, copy_id, task["id"], f"Decision: {ALLOW}")
        for _ in range(2):
            failed, picked = await _call(client, office, AGENT_USE_TOOL_NAME, agent_id=builder_id)
            assert not failed, picked
            assert picked["can_file"] is True and "asked" not in picked
        assert _readers(db_uri, builder_id) == [omni_id, copy_id]
        assert len(_asks(db_uri, copy_id, task["id"])) == 1
        assert AGENT_USE_ASK_LABEL not in _labels(db_uri, copy_id, task["id"])
    finally:
        await _stop(stops)


async def test_a_person_can_refuse_and_a_lead_with_no_task_is_refused(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, workers, _turns, stops = await _activated(client, db_uri)
    try:
        failed, builder = await _call(
            client, _agent_in(db_uri, omni_id), AGENT_CREATE_TOOL_NAME, name=BUILDER
        )
        assert not failed, builder
        builder_id = builder["id"]
        copy_id = await _copy(client, "Omni copy")
        office, task = await _office_on_task(client, db_uri, workers, copy_id, "Build one")
        failed, receipt = await _call(client, office, AGENT_USE_TOOL_NAME, agent_id=builder_id)
        assert not failed and receipt["asked"] is True, receipt
        await _answer(client, copy_id, task["id"], DONT_ALLOW)
        # Past a page of later activity, the refusal still holds.
        for n in range(105):
            await _answer(client, copy_id, task["id"], f"note {n}")
        failed, refused = await _call(client, office, AGENT_USE_TOOL_NAME, agent_id=builder_id)
        assert failed and refused == USE_DECLINED.format(name=BUILDER), refused
        # The refusal holds: picking again doesn't ask the person again.
        failed, refused = await _call(client, office, AGENT_USE_TOOL_NAME, agent_id=builder_id)
        assert failed and refused == USE_DECLINED.format(name=BUILDER), refused
        assert len(_asks(db_uri, copy_id, task["id"])) == 1
        assert _readers(db_uri, builder_id) == [omni_id]

        # A Lead has no task to ask on, even when it relays the name itself; a person
        # naming Builder in the message that starts the turn lets it pick Builder.
        lead = _role_session(db_uri, copy_id, LEAD_IDENTITY_UUID)
        _said(db_uri, lead, "Give this to Builder.", pending_mark(time.time()))
        failed, refused = await _call(client, lead, AGENT_USE_TOOL_NAME, agent_id=builder_id)
        assert failed and refused == USE_NOT_LINKED.format(name=BUILDER), refused
        _said(db_uri, lead, "Please give this to builder.", person_mark(time.time()))
        failed, picked = await _call(client, lead, AGENT_USE_TOOL_NAME, agent_id=builder_id)
        assert not failed, picked
        assert _readers(db_uri, builder_id) == [omni_id, copy_id]
        assert _tickets(db_uri, builder_id) == []
    finally:
        await _stop(stops)
