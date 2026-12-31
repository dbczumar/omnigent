"""An agent made from another agent's instructions keeps its work on its own board.

Through the real server app: a person makes a new agent whose instructions name the owner's
real Builder agent. When the copy holds a task, its back office can't pick Builder or file on
Builder's board, so nothing lands or asks there. The task stays on the copy's own board. A
person naming Builder in the message that starts the turn is what lets the copy pick it.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, AGENT_USE_TOOL_NAME
from omnigent.omni_agents.tools import USE_NOT_LINKED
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


async def test_a_copy_holding_a_task_files_only_on_its_own_board(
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
        created = await client.post(
            "/v1/omni-agents",
            headers=HEADERS,
            json={"name": "Omni copy", "instructions": COPIED_INSTRUCTIONS},
        )
        assert created.status_code == 200, created.text
        copy_id = created.json()["id"]
        activated = await client.post(f"/v1/omni-agents/{copy_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text

        office, task = await _office_on_task(
            client, db_uri, workers, copy_id, "Build an agent for release notes"
        )
        assert (await _listed(client, office))[BUILDER]["can_file"] is False
        failed, refused = await _call(client, office, AGENT_USE_TOOL_NAME, agent_id=builder_id)
        assert failed and refused == USE_NOT_LINKED.format(name=BUILDER), refused
        failed, refused = await _call(
            client,
            office,
            "project_ticket_file",
            project_id=builder_id,
            title="Build an agent for release notes",
        )
        assert failed, refused

        # Nothing reached Builder: no link, no ticket, so no ask either.
        assert _readers(db_uri, builder_id) == [omni_id]
        assert _tickets(db_uri, builder_id) == []
        assert task["id"] in {ticket.id for ticket in _tickets(db_uri, copy_id)}

        # Its Lead can't either, even when it relays the name itself; a person naming
        # Builder in the message that starts the turn lets it pick Builder.
        lead = _role_session(db_uri, copy_id, LEAD_IDENTITY_UUID)
        _said(db_uri, lead, "Give this to Builder.", pending_mark(time.time()))
        failed, refused = await _call(client, lead, AGENT_USE_TOOL_NAME, agent_id=builder_id)
        assert failed and refused == USE_NOT_LINKED.format(name=BUILDER), refused
        _said(db_uri, lead, "Please give this to builder.", person_mark(time.time()))
        failed, picked = await _call(client, lead, AGENT_USE_TOOL_NAME, agent_id=builder_id)
        assert not failed, picked
        assert _readers(db_uri, builder_id) == [omni_id, copy_id]
    finally:
        await _stop(stops)
