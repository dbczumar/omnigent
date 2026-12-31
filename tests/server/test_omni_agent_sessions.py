"""An Omni Agent's sessions: activation, Omni's guidance and the one-call task tool.

Runs through the real server app: the activation route, the Factory MCP gateway a
native harness reaches over its tool bridge, and the session-init instructions a
runner passes to the CLI at launch.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.entities import Conversation
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.factory.instructions import UNTRUSTED_INPUT_NOTICE, FactoryInstructionsProvider
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore, factory_settings
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.tools import FactoryTools
from omnigent.omni_agents.guidance import (
    CENTRAL_LIST_GUIDANCE,
    CONFLICT_ORDER,
    DEFAULT_AGENT_PURPOSE,
    DELIVERABLES_GUIDANCE,
    KEEP_GOING_GUIDANCE,
    LEAD_KEEP_GOING_GUIDANCE,
    LEAD_OMNI_GUIDANCE,
    OMNI_GUIDANCE,
    ROLE_OMNI_GUIDANCE,
    SCRATCH_FILES_GUIDANCE,
    OmniGuidanceProvider,
)
from omnigent.omni_agents.preferences import OmniPreferencesInstructionsProvider
from omnigent.omni_agents.skill_tools import OmniSkillsInstructionsProvider
from omnigent.omni_agents.tools import TASK_LABEL_KEY, OmniTaskTools
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.session_instructions import (
    current_session_instructions,
    register_session_instructions_provider,
)
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.omni_guidance import assert_skill_copies
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call, _rpc

pytestmark = pytest.mark.asyncio

INSTRUCTIONS = "Keep Alice's release work moving."


def _agent_project(
    db_uri: str,
    *,
    owner: str = ALICE,
    name: str = "Omni",
    builtin: str | None = "omni",
    description: str | None = None,
) -> str:
    """An Omni Agent's hidden project, stored the way agent creation stores it."""
    block: dict[str, Any] = {"v": 1, "instructions": INSTRUCTIONS}
    if description is not None:
        block["description"] = description
    if builtin is not None:
        block["builtin"] = builtin
    project = SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex,
        name=name,
        user_id=owner,
        config={"omni_agent": block},
    )
    return project.id


def _register(client: Any) -> list[Any]:
    """Register the providers as server startup does; these test apps skip startup."""
    factory = client._transport.app.state.factory
    return [
        register_session_instructions_provider(OmniGuidanceProvider(factory)),
        register_session_instructions_provider(FactoryInstructionsProvider(factory)),
        register_session_instructions_provider(OmniSkillsInstructionsProvider(factory)),
        register_session_instructions_provider(OmniPreferencesInstructionsProvider(factory)),
        factory.register_tool_provider(FactoryTools(factory)),
        factory.register_tool_provider(OmniTaskTools(factory)),
    ]


async def test_track_message_records_a_task_on_the_agents_board(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        # Before activation, the agent's sessions get neither guidance nor board tools.
        thread = _agent_in(db_uri, project_id)
        conversations = SqlAlchemyConversationStore(db_uri)
        conv = conversations.get_conversation(thread[ORCHESTRATION_SOURCE_HEADER])
        assert conv is not None
        assert current_session_instructions(conv) is None

        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        assert activated.json()["active"] is True
        # Idempotent: a second open changes nothing.
        again = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert again.status_code == 200, again.text
        stored = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert stored is not None
        assert factory_settings(stored.config).get("mandate") == INSTRUCTIONS
        assert SqlAlchemyFactorySettingsStore(db_uri).lead_exists(project_id)

        # The native launch text: Omni's guidance, then Factory's notice and mandate.
        text = current_session_instructions(conv)
        assert text is not None
        guidance = OMNI_GUIDANCE.format(name="Omni", purpose=DEFAULT_AGENT_PURPOSE)
        assert text.startswith(guidance)
        assert text.index(UNTRUSTED_INPUT_NOTICE) > text.index(guidance)
        assert INSTRUCTIONS in text
        # Omni watches the other agents' tasks in its list without taking them over.
        assert CENTRAL_LIST_GUIDANCE in text

        # The bridge offers the task tool next to the board tools.
        listed = await _rpc(client, thread, "tools/list")
        names = [tool["name"] for tool in listed.json()["result"]["tools"]]
        assert "omni_task_record" in names and "ticket_create" in names

        failed, receipt = await _call(
            client,
            thread,
            "omni_task_record",
            title="Renew the staging certificate",
            details="It expires Friday.",
        )
        assert not failed, receipt
        assert receipt["reference"] == f"T-{receipt['number']}"
        assert receipt["title"] == "Renew the staging certificate"
        ticket = SqlAlchemyProjectTicketStore(db_uri).get_ticket(project_id, receipt["id"])
        assert ticket is not None
        assert ticket.title == "Renew the staging certificate"
        assert ticket.description == "It expires Friday."
        assert {label["key"] for label in ticket.labels} >= {TASK_LABEL_KEY}

        # Role sessions on the agent's board get only the order that settles conflicts,
        # then Factory's text, without the front desk's guidance.
        conversations.set_labels(conv.id, {PROJECT_IDENTITY_LABEL_KEY: "0" * 32})
        role = conversations.get_conversation(conv.id)
        assert role is not None
        role_text = current_session_instructions(role) or ""
        assert role_text.startswith(
            ROLE_OMNI_GUIDANCE.format(name="Omni", purpose=DEFAULT_AGENT_PURPOSE)
        )
        assert guidance not in role_text and CONFLICT_ORDER in role_text
    finally:
        for stop in unregister:
            stop()


async def test_a_created_agent_and_its_workers_take_the_clear_next_step(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = _agent_project(
            db_uri,
            name="On-call helper",
            builtin=None,
            description="Pages the on-call engineer and drafts the incident notes.",
        )
        thread = _agent_in(db_uri, project_id)
        conversations = SqlAlchemyConversationStore(db_uri)
        conv = conversations.get_conversation(thread[ORCHESTRATION_SOURCE_HEADER])
        assert conv is not None
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text

        text = current_session_instructions(conv) or ""
        purpose = "Pages the on-call engineer and drafts the incident notes"
        assert text.startswith(OMNI_GUIDANCE.format(name="On-call helper", purpose=purpose))
        # The agent knows what it's for from its first line.
        assert (
            "You are On-call helper, an Omni Agent. What you're for, as your description "
            'puts it: "Pages the on-call engineer and drafts the incident notes".'
        ) in text
        # The front desk loads these shared rules from its skills; each copy matches the role's.
        assert "load the `omni-work-habits` skill" in text
        assert_skill_copies("omni-work-habits", KEEP_GOING_GUIDANCE)
        assert_skill_copies("omni-work-habits", SCRATCH_FILES_GUIDANCE)
        assert_skill_copies("omni-work-habits", DELIVERABLES_GUIDANCE)
        # Only the built-in Omni's list carries other agents' tasks.
        assert CENTRAL_LIST_GUIDANCE not in text

        conversations.set_labels(conv.id, {PROJECT_IDENTITY_LABEL_KEY: "0" * 32})
        role = conversations.get_conversation(conv.id)
        assert role is not None
        role_text = current_session_instructions(role) or ""
        assert role_text.startswith(
            ROLE_OMNI_GUIDANCE.format(name="On-call helper", purpose=purpose)
        )
        assert KEEP_GOING_GUIDANCE in role_text
        assert SCRATCH_FILES_GUIDANCE in role_text
        assert DELIVERABLES_GUIDANCE in role_text

        # The Lead does no ticket work itself, so it keeps only the short rules.
        conversations.set_labels(conv.id, {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID})
        lead = conversations.get_conversation(conv.id)
        assert lead is not None
        lead_text = current_session_instructions(lead) or ""
        assert lead_text.startswith(
            LEAD_OMNI_GUIDANCE.format(name="On-call helper", purpose=purpose)
        )
        assert LEAD_KEEP_GOING_GUIDANCE in lead_text
        assert SCRATCH_FILES_GUIDANCE not in lead_text
        assert DELIVERABLES_GUIDANCE not in lead_text
    finally:
        for stop in unregister:
            stop()


async def test_task_tool_refuses_outside_an_agents_project(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        created = await client.post(
            "/v1/projects", json={"name": "Board", "config": {}}, headers=HEADERS
        )
        assert created.status_code == 200, created.text
        project_id = created.json()["id"]
        SqlAlchemyFactorySettingsStore(db_uri).update(
            project_id, actor_user_id=ALICE, changes={"enabled": True}
        )
        session = _agent_in(db_uri, project_id)
        failed, text = await _call(
            client, session, "omni_task_record", parse_json=False, title="Anything"
        )
        assert failed and "only works in an Omni Agent" in text
        conv = SqlAlchemyConversationStore(db_uri).get_conversation(
            session[ORCHESTRATION_SOURCE_HEADER]
        )
        assert isinstance(conv, Conversation)
        assert "## Omni Agent" not in (current_session_instructions(conv) or "")
    finally:
        for stop in unregister:
            stop()


async def test_only_the_owner_activates_an_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id = _agent_project(db_uri)
    denied = await client.post(
        f"/v1/omni-agents/{project_id}/activate", headers={"X-Forwarded-Email": BOB}
    )
    assert denied.status_code == 404, denied.text
    ordinary = await client.post("/v1/projects", json={"name": "P", "config": {}}, headers=HEADERS)
    plain = await client.post(f"/v1/omni-agents/{ordinary.json()['id']}/activate", headers=HEADERS)
    assert plain.status_code == 404, plain.text


async def test_an_agent_cannot_activate_and_a_cleared_mandate_stays_clear(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id = _agent_project(db_uri)
    from_agent = await client.post(
        f"/v1/omni-agents/{project_id}/activate",
        headers={**HEADERS, ORCHESTRATION_SOURCE_HEADER: "0" * 32},
    )
    assert from_agent.status_code == 403, from_agent.text
    assert (
        await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    ).is_success
    factory = client._transport.app.state.factory
    factory.settings.update(project_id, actor_user_id=ALICE, changes={"mandate": ""})
    again = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert again.is_success, again.text
    stored = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert stored is not None
    assert not factory_settings(stored.config).get("mandate")
