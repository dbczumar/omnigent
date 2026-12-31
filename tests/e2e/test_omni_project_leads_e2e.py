"""E2E: a project's Lead hands a shared agent work, hears its progress, and Omni reaches it.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then
drives it over HTTP through the same MCP gateway a native harness uses. Dave's Deploys
agent is shared with Alice, whose Release board's Lead files on it and links the ticket
under its own. Deploys' Lead reports progress, which the server saves as a turn on the
Release Lead's session, and Alice's chat with Omni sends that Lead a message the same way.
"""

from __future__ import annotations

import uuid

import httpx

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.project_leads import (
    AGENT_LIST_FOR_LEAD_TOOL_NAME,
    LEAD_MESSAGE_TOOL_NAME,
    LEAD_REPORT_TOOL_NAME,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT, LEVEL_READ
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.host_store import HostStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call, _rpc
from tests.server.test_omni_agent_create import _plain_board
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project
from tests.server.test_omni_project_leads import DAVE, _lead

DAVES = {"X-Forwarded-Email": DAVE}


async def _offered_project_leads(client: httpx.AsyncClient, headers: dict[str, str]) -> set[str]:
    """The project-lead tools a session is offered on its real ``tools/list``."""
    listed = await _rpc(client, headers, "tools/list")
    assert listed.status_code == 200, listed.text
    names = {tool["name"] for tool in listed.json()["result"]["tools"]}
    return names & {AGENT_LIST_FOR_LEAD_TOOL_NAME, LEAD_REPORT_TOOL_NAME, LEAD_MESSAGE_TOOL_NAME}


def _saved_turn(db_uri: str, session_id: str, needle: str) -> str:
    """The held turn on *session_id* that mentions *needle*, as JSON, checking its author."""
    items, _ = SqlAlchemyConversationStore(db_uri).list_pending_inputs_page(session_id)
    found = [item for item in items if needle in item.data.model_dump_json()]
    assert found, [item.data.model_dump_json() for item in items]
    assert found[-1].created_by == ALICE
    return found[-1].data.model_dump_json()


async def test_a_project_lead_works_with_a_shared_agent_and_omni_reaches_it(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards the three Done-when paths on a real server: hand off, report, Omni's message."""
    client, db_uri = factory_server
    board = _plain_board(db_uri)
    # Saving a reader checks that the saver can read it, so Dave needs read on Alice's board.
    board_project = SqlAlchemyProjectStore(db_uri).get(board, user_id=ALICE)
    assert board_project is not None
    SqlProjectShareProvider(db_uri).grant(board_project, DAVE, LEVEL_READ, actor=ALICE)

    # Dave's Deploys agent, shared with Alice and open to her Release board's filings.
    daves_omni = _agent_project(db_uri, owner=DAVE)
    activated = await client.post(f"/v1/omni-agents/{daves_omni}/activate", headers=DAVES)
    assert activated.status_code == 200, activated.text
    failed, made = await _call(
        client,
        _session(db_uri, daves_omni, DAVE),
        "omni_agent_create",
        name="Deploys",
        description="Ships releases",
        instructions="Run each deploy through staging first.",
    )
    assert not failed, made
    deploys = made["id"]
    project = SqlAlchemyProjectStore(db_uri).get(deploys, user_id=DAVE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, ALICE, LEVEL_EDIT, actor=DAVE)
    changed = await client.patch(
        f"/v1/projects/{deploys}/factory/settings",
        headers=DAVES,
        json={"board_readers": [daves_omni, board]},
    )
    assert changed.status_code == 200, changed.text

    # 1. The Release Lead finds Deploys, files on it and links the ticket under its own.
    release_lead = _lead(db_uri, board, ALICE)
    # A plain project's Lead is offered only the agent list; the other two can't succeed there.
    assert await _offered_project_leads(client, release_lead) == {AGENT_LIST_FOR_LEAD_TOOL_NAME}
    failed, listed = await _call(client, release_lead, AGENT_LIST_FOR_LEAD_TOOL_NAME)
    assert not failed, listed
    row = next(row for row in listed["data"] if row["id"] == deploys)
    assert row["shared"] is True and row["can_file"] is True
    failed, parent = await _call(client, release_lead, "ticket_create", title="Spring release")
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

    # 2. Deploys' Lead finishes its ticket and reports; the Release Lead gets the report
    # as a turn on its session, and moves its own ticket from it.
    deploys_lead = _lead(db_uri, deploys, DAVE)
    # The Release Lead's host is asleep, so its turns are saved and held for it to wake.
    lead_session = release_lead[ORCHESTRATION_SOURCE_HEADER]
    asleep = uuid.uuid4().hex
    HostStore(db_uri).upsert_on_connect(asleep, "alices-host", ALICE)
    SqlAlchemyConversationStore(db_uri).set_host_id(lead_session, asleep, workspace="/work")
    failed, moved = await _call(
        client, deploys_lead, "ticket_update", ticket_id=filed["id"], stage_id="in_progress"
    )
    assert not failed, moved
    failed, sent = await _call(
        client, deploys_lead, LEAD_REPORT_TOOL_NAME, ticket_id=filed["id"], note="Staging green."
    )
    assert not failed, sent
    assert sent["status"] == "queued"
    report = _saved_turn(db_uri, lead_session, "Progress report")
    assert parent["id"] in report and filed["id"] in report and "Staging green." in report
    failed, updated = await _call(
        client, release_lead, "ticket_update", ticket_id=parent["id"], stage_id="in_progress"
    )
    assert not failed, updated
    stored = SqlAlchemyProjectTicketStore(db_uri).get_ticket(board, parent["id"])
    assert stored is not None and stored.stage_id == "in_progress"

    # 3. Alice asks Omni about the Release board; the message reaches its Lead.
    listed = await client.get("/v1/omni-agents", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    alices_omni = next(row["id"] for row in listed.json()["data"] if row.get("builtin"))
    activated = await client.post(f"/v1/omni-agents/{alices_omni}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omnis_chat = _session(db_uri, alices_omni, ALICE)
    assert LEAD_MESSAGE_TOOL_NAME in await _offered_project_leads(client, omnis_chat)
    failed, sent = await _call(
        client,
        omnis_chat,
        LEAD_MESSAGE_TOOL_NAME,
        project_id=board,
        message="Add a ticket to update the changelog.",
    )
    assert not failed, sent
    message = _saved_turn(db_uri, lead_session, "update the changelog")
    assert "Message from Omni" in message
