"""Agents create agents, and an agent's Managers pass its owner-only checks.

Runs through the real server app: the Factory MCP gateway a native harness reaches
over its tool bridge, and the Factory routes people use. Alice owns Omni; Bob is a
Manager of it and Carol an Editor.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore, factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents import MANAGER_ACTS_AS_OWNER_WARNING
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio

BOB = "bob@example.com"
CAROL = "carol@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


def _plain_board(db_uri: str) -> str:
    """An ordinary Factory project of Alice's, not an agent's."""
    project = SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex, name="Release board", user_id=ALICE, config={}
    )
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project.id, actor_user_id=ALICE, changes={"enabled": True}
    )
    return project.id


async def _omni_with_team(client: Any, db_uri: str) -> str:
    """Alice's active Omni, with Bob as a Manager and Carol as an Editor."""
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    shares = SqlProjectShareProvider(db_uri)
    shares.grant(project, BOB, LEVEL_MANAGE, actor=ALICE)
    shares.grant(project, CAROL, LEVEL_EDIT, actor=ALICE)
    return project_id


async def test_omnis_front_lead_creates_a_private_agent_and_hands_it_a_ticket(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a new agent copies its creator's access, nests under it and takes a ticket."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        front_lead = _session(db_uri, omni_id, ALICE)

        failed, made = await _call(
            client,
            front_lead,
            AGENT_CREATE_TOOL_NAME,
            name="Deploys",
            description="Ships releases",
            instructions="Run each deploy through staging first.",
        )
        assert not failed, made
        assert made["owner"] == ALICE
        assert made["managers"] == [BOB]
        assert made["parent_id"] == omni_id
        assert "Deploys" in made["announcement"]

        # Private, with Omni's owner and Managers; Omni's Editor gets nothing.
        project = SqlAlchemyProjectStore(db_uri).get(made["id"], user_id=ALICE)
        assert project is not None and project.user_id == ALICE
        shares = SqlProjectShareProvider(db_uri)
        assert shares.level(project, BOB) == LEVEL_MANAGE
        assert shares.level(project, CAROL) is None
        # It's on, with its instructions as its mandate, and Omni's board may file on it.
        settings = factory_settings(project.config)
        assert settings.get("enabled") is True
        assert settings.get("mandate") == "Run each deploy through staging first."
        assert settings.get("board_readers") == [omni_id]

        # It nests under Omni in Alice's Agents list, and can be chatted with directly.
        listed = await client.get("/v1/omni-agents", headers=HEADERS)
        assert listed.status_code == 200, listed.text
        rows = {row["id"]: row for row in listed.json()["data"]}
        assert rows[made["id"]]["parent_id"] == omni_id
        thread = await client.get(f"/v1/omni-agents/{made['id']}/thread", headers=HEADERS)
        assert thread.status_code == 200, thread.text

        # Omni's Lead hands it a ticket, which lands on its board for its team to start.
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
            project_id=made["id"],
            title="Deploy the spring release",
            description="Through staging, then production.",
        )
        assert not failed, filed
        ticket = SqlAlchemyProjectTicketStore(db_uri).get_ticket(made["id"], filed["id"])
        assert ticket is not None and ticket.requested_by == ALICE

        # Access is its own from now on: revoking Bob on Omni leaves him on Deploys.
        omni = SqlAlchemyProjectStore(db_uri).get(omni_id, user_id=ALICE)
        assert omni is not None
        shares.revoke(omni, BOB, actor=ALICE)
        assert shares.level(project, BOB) == LEVEL_MANAGE
    finally:
        for undo in unregister:
            undo()


async def test_creating_an_agent_refuses_outside_an_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that only an agent's own sessions can create agents."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        session = _session(db_uri, _plain_board(db_uri), ALICE)
        failed, text = await _call(
            client, session, AGENT_CREATE_TOOL_NAME, parse_json=False, name="Deploys"
        )
        assert failed and "only works in an Omni Agent's sessions" in text
    finally:
        for undo in unregister:
            undo()


async def test_creating_an_agent_needs_a_manager_and_leaves_nothing_on_failure(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that an Editor can't create an agent and a failed creation leaves none behind."""
    client = client_for("factory")
    omni_id = await _omni_with_team(client, db_uri)
    projects = SqlAlchemyProjectStore(db_uri)
    before = {p.id for p in projects.list(user_id=ALICE)}
    unregister = _register(client)
    try:
        carols = _session(db_uri, omni_id, CAROL)
        failed, text = await _call(
            client, carols, AGENT_CREATE_TOOL_NAME, parse_json=False, name="Deploys"
        )
        assert failed and "needs Manager access" in text
        # Within the tool's limit, but over the mandate's once JSON-escaped.
        alices = _session(db_uri, omni_id, ALICE)
        failed, text = await _call(
            client,
            alices,
            AGENT_CREATE_TOOL_NAME,
            parse_json=False,
            name="Deploys",
            instructions="\u00e9" * 8000,
        )
        assert failed and "mandate" in text
    finally:
        for undo in unregister:
            undo()
    assert {p.id for p in projects.list(user_id=ALICE)} == before


async def test_an_agents_manager_passes_owner_only_checks_and_an_editor_doesnt(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a Manager passes an agent's owner-only checks and an Editor doesn't."""
    client = client_for("factory")
    omni_id = await _omni_with_team(client, db_uri)
    other_id = _plain_board(db_uri)
    # A board reader must be a project the changer can read, so Bob gets read access first.
    other_project = SqlAlchemyProjectStore(db_uri).get(other_id, user_id=ALICE)
    assert other_project is not None
    SqlProjectShareProvider(db_uri).grant(other_project, BOB, LEVEL_READ, actor=ALICE)

    # board_readers is an owner-only setting; an agent's Manager may change it.
    settings = f"/v1/projects/{omni_id}/factory/settings"
    readers = {"board_readers": [other_id]}
    changed = await client.patch(settings, headers=_as(BOB), json=readers)
    assert changed.status_code == 200, changed.text
    assert changed.json()["board_readers"] == [other_id]
    refused = await client.patch(settings, headers=_as(CAROL), json=readers)
    assert refused.status_code == 403, refused.text

    # On an ordinary project a Manager still can't.
    other = SqlAlchemyProjectStore(db_uri).get(other_id, user_id=ALICE)
    assert other is not None
    SqlProjectShareProvider(db_uri).grant(other, BOB, LEVEL_MANAGE, actor=ALICE)
    refused = await client.put(
        f"/v1/projects/{other_id}/factory", headers=_as(BOB), json={"enabled": False}
    )
    assert refused.status_code == 404, refused.text
    refused = await client.patch(
        f"/v1/projects/{other_id}/factory/settings",
        headers=_as(BOB),
        json={"board_readers": [omni_id]},
    )
    assert refused.status_code == 403, refused.text

    # Turning Factory off is owner-only too; the agent's Manager may, its Editor can't.
    route = f"/v1/projects/{omni_id}/factory"
    refused = await client.put(route, headers=_as(CAROL), json={"enabled": False})
    assert refused.status_code == 403, refused.text
    turned = await client.put(route, headers=_as(BOB), json={"enabled": False})
    assert turned.status_code == 200, turned.text


async def test_granting_manager_on_an_agent_that_runs_as_you_warns(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards the non-blocking warning on granting Manager on an agent that runs as you."""
    client = client_for("factory")
    omni_id = await _omni_with_team(client, db_uri)
    shares = f"/v1/projects/{omni_id}/factory/shares"

    granted = await client.put(
        f"{shares}/dana@example.com", headers=HEADERS, json={"level": "manager"}
    )
    assert granted.status_code == 200, granted.text
    assert granted.json()["warning"] == MANAGER_ACTS_AS_OWNER_WARNING
    editor = await client.put(
        f"{shares}/erin@example.com", headers=HEADERS, json={"level": "editor"}
    )
    assert editor.status_code == 200, editor.text
    assert "warning" not in editor.json()
    listed = await client.get(shares, headers=HEADERS)
    assert listed.status_code == 200, listed.text
    assert listed.json()["manager_warning"] == MANAGER_ACTS_AS_OWNER_WARNING

    # An ordinary project's Managers can't act as its owner, so there's no warning.
    project_id = _plain_board(db_uri)
    plain = await client.put(
        f"/v1/projects/{project_id}/factory/shares/dana@example.com",
        headers=HEADERS,
        json={"level": "manager"},
    )
    assert plain.status_code == 200, plain.text
    assert "warning" not in plain.json()
    listed = await client.get(f"/v1/projects/{project_id}/factory/shares", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    assert listed.json()["manager_warning"] is None
