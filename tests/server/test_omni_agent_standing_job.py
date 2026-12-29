"""A standing job an Omni Agent is given lands in its description and its mandate.

Alice owns the agent, Bob is an Editor and Vic a Viewer. An Editor can set the description
but not the rules; only a Manager's chat changes the rules, so the mandate waits for one.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents.guidance import MANDATE_TOOL_NAME
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_READ
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

VIC = "vic@example.com"
#: The tool's name is spelled out here, so a server without it fails on the call itself.
DESCRIBE_TOOL = "omni_agent_describe"
DESCRIPTION = "Triages PagerDuty alerts each morning."
JOB_SECTION = "Standing job"
JOB_RULE = "Triage the PagerDuty alerts each morning and post a summary."
#: The prompt's heading for an agent with no description; spelled out so the test reads the text.
EMPTY_DESCRIPTION_HEADING = "### Your description is empty"


def _startup_text(db_uri: str, headers: dict[str, str]) -> str:
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
        headers[ORCHESTRATION_SOURCE_HEADER]
    )
    assert conversation is not None
    text = current_session_instructions(conversation)
    assert text is not None
    return text


async def _agent(client: Any, project_id: str) -> dict[str, Any]:
    response = await client.get(f"/v1/omni-agents/{project_id}", headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_standing_job_sets_the_description_and_the_mandate(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        alice = _session(db_uri, project_id, ALICE)
        # Nothing says what the agent is for yet, so its prompt asks for it.
        assert EMPTY_DESCRIPTION_HEADING in _startup_text(db_uri, alice)

        failed, receipt = await _call(client, alice, DESCRIBE_TOOL, description=DESCRIPTION)
        assert not failed, receipt
        assert receipt == {"description": DESCRIPTION}
        failed, receipt = await _call(
            client,
            alice,
            MANDATE_TOOL_NAME,
            operation="add_section",
            section=JOB_SECTION,
            text=JOB_RULE,
        )
        assert not failed, receipt

        agent = await _agent(client, project_id)
        assert agent["description"] == DESCRIPTION
        assert JOB_RULE in agent["instructions"]
        # Once described, the prompt no longer asks for a description.
        assert EMPTY_DESCRIPTION_HEADING not in _startup_text(db_uri, alice)
    finally:
        for stop in unregister:
            stop()


async def test_an_editor_sets_the_description_but_the_mandate_waits_for_a_manager(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        bob = _session(db_uri, project_id, BOB)

        failed, receipt = await _call(client, bob, DESCRIBE_TOOL, description=DESCRIPTION)
        assert not failed, receipt
        failed, text = await _call(
            client,
            bob,
            MANDATE_TOOL_NAME,
            parse_json=False,
            operation="add_section",
            section=JOB_SECTION,
            text=JOB_RULE,
        )
        assert failed and "Editor" in text, text

        agent = await _agent(client, project_id)
        assert agent["description"] == DESCRIPTION
        assert JOB_RULE not in (agent["instructions"] or "")
    finally:
        for stop in unregister:
            stop()


async def test_a_viewer_cannot_set_the_description(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert project is not None
        SqlProjectShareProvider(db_uri).grant(project, VIC, LEVEL_READ, actor=ALICE)
        vic = _session(db_uri, project_id, VIC)

        failed, text = await _call(
            client, vic, DESCRIBE_TOOL, parse_json=False, description="Something else."
        )
        assert failed and "Refused" in text and "Viewer" in text, text
        assert (await _agent(client, project_id))["description"] in (None, "")
    finally:
        for stop in unregister:
            stop()
