"""A project's Lead hands work to a shared agent, hears its progress, and Omni reaches it.

Runs through the real server app and its Factory MCP gateway. Dave owns an agent,
Deploys, and shares it with Alice as an Editor. Alice owns a plain Release board, whose
Lead files on Deploys and places that ticket under its own; Deploys' Lead reports back,
and Alice's chat with Omni messages the Release board's Lead. Turn delivery is recorded
instead of started, since these test apps run no harness.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME
from omnigent.omni_agents.project_leads import (
    AGENT_LIST_FOR_LEAD_TOOL_NAME,
    LEAD_MESSAGE_TOOL_NAME,
    LEAD_REPORT_TOOL_NAME,
    NO_LIVE_LEAD,
    NO_REQUESTER,
    NOT_A_PROJECT_LEAD,
    NOT_AN_AGENT_LEAD,
    NOT_DELIVERED_YET,
    NOT_OMNIS_CHAT,
    PROJECT_NOT_FOUND,
    ProjectLeadTools,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT, LEVEL_READ
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _plain_board
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio

DAVE = "dave@example.com"
CAROL = "carol@example.com"


def _lead(db_uri: str, project_id: str, owner: str) -> dict[str, str]:
    """Headers of *project_id*'s live Lead session, run by its owner."""
    headers = _session(db_uri, project_id, owner)
    session_id = headers[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyConversationStore(db_uri).set_labels(
        session_id, {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID}
    )
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(
        project_id, LEAD_IDENTITY_UUID, session_id
    )
    return headers


async def _daves_shared_agent(client: Any, db_uri: str, board: str) -> str:
    """Dave's Deploys agent, shared with Alice as an Editor and open to *board*'s filings."""
    daves = {"X-Forwarded-Email": DAVE}
    omni_id = _agent_project(db_uri, owner=DAVE)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=daves)
    assert activated.status_code == 200, activated.text
    failed, made = await _call(
        client,
        _session(db_uri, omni_id, DAVE),
        AGENT_CREATE_TOOL_NAME,
        name="Deploys",
        description="Ships releases",
        instructions="Run each deploy through staging first.",
    )
    assert not failed, made
    deploys = made["id"]
    project = SqlAlchemyProjectStore(db_uri).get(deploys, user_id=DAVE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, ALICE, LEVEL_EDIT, actor=DAVE)
    # Board readers must be readable by whoever changes them.
    board_project = SqlAlchemyProjectStore(db_uri).get(board, user_id=ALICE)
    assert board_project is not None
    SqlProjectShareProvider(db_uri).grant(board_project, DAVE, LEVEL_READ, actor=ALICE)
    changed = await client.patch(
        f"/v1/projects/{deploys}/factory/settings",
        headers=daves,
        json={"board_readers": [omni_id, board]},
    )
    assert changed.status_code == 200, changed.text
    return deploys


class _Deliveries:
    """Records turns delivered to sessions, as the session plane would accept them."""

    def __init__(self) -> None:
        self.turns: list[tuple[str, Any]] = []
        self.answer: bool | None = True

    async def deliver(self, session_id: str, request: Any) -> bool | None:
        self.turns.append((session_id, request))
        return self.answer


def _record_deliveries(client: Any) -> _Deliveries:
    deliveries = _Deliveries()
    client._transport.app.state.turn_delivery = SimpleNamespace(deliver=deliveries.deliver)
    return deliveries


async def test_a_project_lead_hands_a_shared_agent_work_and_hears_its_progress(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards the loop: list, file, link, report progress, then the lead moves its ticket."""
    client = client_for("factory")
    unregister = _register(client)
    unregister.append(
        client._transport.app.state.factory.register_tool_provider(
            ProjectLeadTools(client._transport.app.state.factory)
        )
    )
    deliveries = _record_deliveries(client)
    try:
        board = _plain_board(db_uri)
        deploys = await _daves_shared_agent(client, db_uri, board)
        release_lead = _lead(db_uri, board, ALICE)
        deploys_lead = _lead(db_uri, deploys, DAVE)

        # The Release Lead finds Deploys among the agents Alice can use, open to filing.
        failed, listed = await _call(client, release_lead, AGENT_LIST_FOR_LEAD_TOOL_NAME)
        assert not failed, listed
        rows = {row["id"]: row for row in listed["data"]}
        assert rows[deploys]["name"] == "Deploys"
        assert rows[deploys]["description"] == "Ships releases"
        assert rows[deploys]["can_file"] is True
        # Alice's own Omni is listed too, but no board has opened it to this project.
        assert [row["can_file"] for row in listed["data"] if row["id"] != deploys] == [False]

        # It files on Deploys as a requester and places that ticket under its own.
        failed, parent = await _call(
            client, release_lead, "ticket_create", title="Ship the spring release"
        )
        assert not failed, parent
        failed, filed = await _call(
            client,
            release_lead,
            "project_ticket_file",
            project_id=deploys,
            title="Deploy the spring release",
            description="Through staging, then production.",
        )
        assert not failed, filed
        failed, placed = await _call(
            client,
            release_lead,
            "ticket_child_place",
            ticket_id=parent["id"],
            child_ticket_id=filed["id"],
            child_project_id=deploys,
        )
        assert not failed, placed
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        child = tickets.get_ticket(deploys, filed["id"])
        assert child is not None and child.requested_by == ALICE

        # Deploys' Lead hears of the placement at once, with the parent it reports to.
        [placement] = [
            turn
            for session_id, turn in deliveries.turns
            if session_id == deploys_lead[ORCHESTRATION_SOURCE_HEADER]
            and "placed under" in turn.text
        ]
        # The placement's data is inside the ticket fence; the report duty is trusted text after.
        fence_end = placement.text.index("TICKET_EVENT>>>")
        assert f"placed under ticket `{parent['id']}`" in placement.text[:fence_end]
        assert "project_lead_report" not in placement.text[:fence_end]
        assert f"project_lead_report(ticket_id=`{filed['id']}`)" in placement.text[fence_end:]

        # Deploys' Lead moves its ticket and reports; the report reaches the Release Lead.
        failed, moved = await _call(
            client, deploys_lead, "ticket_update", ticket_id=filed["id"], stage_id="in_progress"
        )
        assert not failed, moved
        failed, sent = await _call(
            client,
            deploys_lead,
            LEAD_REPORT_TOOL_NAME,
            ticket_id=filed["id"],
            note="Staging is green.",
        )
        assert not failed, sent
        assert sent["project_id"] == board
        session_id, turn = deliveries.turns[-1]
        assert session_id == release_lead[ORCHESTRATION_SOURCE_HEADER]
        assert turn.project_id == board and turn.user_id == ALICE
        assert f"your ticket {parent['id']}" in turn.text
        assert filed["id"] in turn.text and "Staging is green." in turn.text
        assert "Stage: In progress" in turn.text and "Untrusted text" in turn.text

        # The Release Lead moves its own ticket from the report.
        failed, updated = await _call(
            client, release_lead, "ticket_update", ticket_id=parent["id"], stage_id="in_progress"
        )
        assert not failed, updated
        parent_ticket = tickets.get_ticket(board, parent["id"])
        assert parent_ticket is not None and parent_ticket.stage_id == "in_progress"

        # A repeat of the same report is the same delivery, so it lands once. Agents may send
        # the note as `message`; that is the same report.
        failed, _ = await _call(
            client,
            deploys_lead,
            LEAD_REPORT_TOOL_NAME,
            ticket_id=filed["id"],
            message="Staging is green.",
        )
        assert not failed
        assert deliveries.turns[-1][1].stable_id == turn.stable_id

        # Two different notes under both names are refused before anything is delivered.
        delivered = len(deliveries.turns)
        failed, refused = await _call(
            client,
            deploys_lead,
            LEAD_REPORT_TOOL_NAME,
            ticket_id=filed["id"],
            note="Staging is green.",
            message="Production is green.",
        )
        assert failed and "not two different texts" in refused
        assert len(deliveries.turns) == delivered
    finally:
        for undo in unregister:
            undo()


async def test_omni_messages_a_projects_lead_for_the_person(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that asking Omni about a project reaches its Lead, and only for its Editors."""
    client = client_for("factory")
    unregister = _register(client)
    unregister.append(
        client._transport.app.state.factory.register_tool_provider(
            ProjectLeadTools(client._transport.app.state.factory)
        )
    )
    deliveries = _record_deliveries(client)
    try:
        board = _plain_board(db_uri)
        release_lead = _lead(db_uri, board, ALICE)
        omni_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text

        chat = _session(db_uri, omni_id, ALICE)
        failed, sent = await _call(
            client,
            chat,
            LEAD_MESSAGE_TOOL_NAME,
            project_id=board,
            message="Please add a ticket to update the changelog.",
        )
        assert not failed, sent
        session_id, turn = deliveries.turns[-1]
        assert session_id == release_lead[ORCHESTRATION_SOURCE_HEADER]
        assert turn.user_id == ALICE and turn.project_id == board
        assert "update the changelog" in turn.text and "requester" in turn.text

        # Carol's chat with her own Omni can't reach a board she has no access to.
        carols_omni = _agent_project(db_uri, owner=CAROL)
        carols = {"X-Forwarded-Email": CAROL}
        activated = await client.post(f"/v1/omni-agents/{carols_omni}/activate", headers=carols)
        assert activated.status_code == 200, activated.text
        failed, text = await _call(
            client,
            _session(db_uri, carols_omni, CAROL),
            LEAD_MESSAGE_TOOL_NAME,
            parse_json=False,
            project_id=board,
            message="Delete everything.",
        )
        assert failed and text == PROJECT_NOT_FOUND
        # Omni's own Lead is a role session, not a person's chat, so it can't either.
        failed, text = await _call(
            client,
            _lead(db_uri, omni_id, ALICE),
            LEAD_MESSAGE_TOOL_NAME,
            parse_json=False,
            project_id=board,
            message="Hello.",
        )
        assert failed and text == NOT_OMNIS_CHAT
        # A capped chat with Omni can't pass a turn on at the person's level either.
        capped = _session(db_uri, omni_id, ALICE)
        SqlAlchemyConversationStore(db_uri).set_labels(
            capped[ORCHESTRATION_SOURCE_HEADER], {"omnigent.turn_level_cap": str(LEVEL_EDIT)}
        )
        failed, text = await _call(
            client,
            capped,
            LEAD_MESSAGE_TOOL_NAME,
            parse_json=False,
            project_id=board,
            message="Hi.",
        )
        assert failed and text == NOT_OMNIS_CHAT
        assert len(deliveries.turns) == 1

        # The plane's answers: refused means no live Lead, and nothing saved means retry.
        deliveries.answer = False
        failed, text = await _call(
            client, chat, LEAD_MESSAGE_TOOL_NAME, parse_json=False, project_id=board, message="A."
        )
        assert failed and text == NO_LIVE_LEAD
        deliveries.answer = None
        failed, text = await _call(
            client, chat, LEAD_MESSAGE_TOOL_NAME, parse_json=False, project_id=board, message="B."
        )
        assert failed and text == NOT_DELIVERED_YET
    finally:
        for undo in unregister:
            undo()


async def test_the_lead_tools_refuse_outside_their_lead_sessions(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that listing needs a project's live Lead and reporting needs a linked ticket."""
    client = client_for("factory")
    unregister = _register(client)
    unregister.append(
        client._transport.app.state.factory.register_tool_provider(
            ProjectLeadTools(client._transport.app.state.factory)
        )
    )
    deliveries = _record_deliveries(client)
    try:
        board = _plain_board(db_uri)
        deploys = await _daves_shared_agent(client, db_uri, board)
        # A plain session on the board isn't its Lead.
        failed, text = await _call(
            client, _session(db_uri, board, ALICE), AGENT_LIST_FOR_LEAD_TOOL_NAME, parse_json=False
        )
        assert failed and text == NOT_A_PROJECT_LEAD
        # A project's Lead can't report as if it were an agent's.
        release_lead = _lead(db_uri, board, ALICE)
        failed, own = await _call(client, release_lead, "ticket_create", title="Local work")
        assert not failed, own
        failed, text = await _call(
            client, release_lead, LEAD_REPORT_TOOL_NAME, parse_json=False, ticket_id=own["id"]
        )
        assert failed and text == NOT_AN_AGENT_LEAD
        # An agent's ticket no other project placed under its own has no one to report to.
        deploys_lead = _lead(db_uri, deploys, DAVE)
        failed, local = await _call(client, deploys_lead, "ticket_create", title="Rotate keys")
        assert not failed, local
        failed, text = await _call(
            client, deploys_lead, LEAD_REPORT_TOOL_NAME, parse_json=False, ticket_id=local["id"]
        )
        assert failed and text == NO_REQUESTER
        assert deliveries.turns == []

        # Once Dave stops the Release board filing on Deploys, its reports stop too.
        failed, parent = await _call(client, release_lead, "ticket_create", title="Release")
        assert not failed, parent
        failed, filed = await _call(
            client, release_lead, "project_ticket_file", project_id=deploys, title="Deploy it"
        )
        assert not failed, filed
        failed, placed = await _call(
            client,
            release_lead,
            "ticket_child_place",
            ticket_id=parent["id"],
            child_ticket_id=filed["id"],
            child_project_id=deploys,
        )
        assert not failed, placed
        changed = await client.patch(
            f"/v1/projects/{deploys}/factory/settings",
            headers={"X-Forwarded-Email": DAVE},
            json={"board_readers": []},
        )
        assert changed.status_code == 200, changed.text
        failed, text = await _call(
            client, deploys_lead, LEAD_REPORT_TOOL_NAME, parse_json=False, ticket_id=filed["id"]
        )
        assert failed and text == NO_REQUESTER
        # Filing pushes its own notice; no progress report went anywhere.
        assert not [turn for _, turn in deliveries.turns if "Progress report" in turn.text]
    finally:
        for undo in unregister:
            undo()
