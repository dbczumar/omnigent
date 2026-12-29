"""E2E: Omni's front lead makes a private agent, and Omni's Lead hands it a ticket.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then
drives it over HTTP: Alice owns Omni, Bob is a Manager of it and Carol an Editor.
Sessions are seeded in the server's SQLite file the way a runner-bound session is
stored, and call tools through the same MCP gateway a native harness uses.
"""

from __future__ import annotations

import httpx

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents import MANAGER_ACTS_AS_OWNER_WARNING
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

BOB = "bob@example.com"
CAROL = "carol@example.com"


async def test_omni_makes_a_private_agent_with_its_managers_and_hands_it_a_ticket(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards creating an agent, copying its access and handing it a ticket, on a real server."""
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    shares = f"/v1/projects/{omni_id}/factory/shares"
    made_manager = await client.put(f"{shares}/{BOB}", headers=HEADERS, json={"level": "manager"})
    assert made_manager.status_code == 200, made_manager.text
    assert made_manager.json()["warning"] == MANAGER_ACTS_AS_OWNER_WARNING
    made_editor = await client.put(f"{shares}/{CAROL}", headers=HEADERS, json={"level": "editor"})
    assert made_editor.status_code == 200, made_editor.text

    # Omni's front lead makes an agent for deploys.
    front_lead = _session(db_uri, omni_id, ALICE)
    failed, made = await _call(
        client,
        front_lead,
        "omni_agent_create",
        name="Deploys",
        instructions="Run each deploy through staging first.",
    )
    assert not failed, made
    deploys = made["id"]
    assert made["owner"] == ALICE and made["managers"] == [BOB]

    # Private, with Omni's owner and Managers, and nested under Omni in Alice's list.
    project = SqlAlchemyProjectStore(db_uri).get(deploys, user_id=ALICE)
    assert project is not None and project.user_id == ALICE
    provider = SqlProjectShareProvider(db_uri)
    assert provider.level(project, BOB) == LEVEL_MANAGE
    assert provider.level(project, CAROL) is None
    listed = await client.get("/v1/omni-agents", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    row = next(agent for agent in listed.json()["data"] if agent["id"] == deploys)
    assert row["parent_id"] == omni_id and row["is_new"] is True
    # It's a real agent of its own: on, with a Lead, and open for a chat.
    assert SqlAlchemyFactorySettingsStore(db_uri).lead_exists(deploys)
    thread = await client.get(f"/v1/omni-agents/{deploys}/thread", headers=HEADERS)
    assert thread.status_code == 200, thread.text

    # Omni's Lead hands it a ticket, which lands on Deploys' board for its Lead.
    lead = _session(db_uri, omni_id, ALICE)
    lead_id = lead[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyConversationStore(db_uri).set_labels(
        lead_id, {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID}
    )
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(
        omni_id, LEAD_IDENTITY_UUID, lead_id
    )
    failed, filed = await _call(
        client,
        lead,
        "project_ticket_file",
        project_id=deploys,
        title="Deploy the spring release",
        description="Through staging, then production.",
    )
    assert not failed, filed
    ticket = SqlAlchemyProjectTicketStore(db_uri).get_ticket(deploys, filed["id"])
    assert ticket is not None and ticket.requested_by == ALICE
    # Omni's Tasks panel lists the handed-over work "via Deploys".
    panel = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": omni_id}, headers=HEADERS
    )
    assert panel.status_code == 200, panel.text
    via = {row["id"]: row["via"] for row in panel.json()["data"]}
    assert via[filed["id"]] == "Deploys"

    # Its Manager passes an owner-only check on it; Omni's Editor has no access at all,
    # and an Editor of Deploys itself is still refused.
    readers = {"board_readers": [omni_id]}
    settings = f"/v1/projects/{deploys}/factory/settings"
    changed = await client.patch(settings, headers={"X-Forwarded-Email": BOB}, json=readers)
    assert changed.status_code == 200, changed.text
    refused = await client.patch(settings, headers={"X-Forwarded-Email": CAROL}, json=readers)
    assert refused.status_code == 404, refused.text
    provider.grant(project, CAROL, LEVEL_EDIT, actor=ALICE)
    refused = await client.patch(settings, headers={"X-Forwarded-Email": CAROL}, json=readers)
    assert refused.status_code == 403, refused.text
