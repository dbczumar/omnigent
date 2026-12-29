# Guards Omni Agent skill delivery on the server: every agent session's init and push carry them.
"""An agent's skills reach the init and the pushed update of every session on its project."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.omni_agents import skill_delivery as agent_skills_module
from omnigent.omni_agents.guidance import OmniGuidanceProvider
from omnigent.omni_agents.skill_delivery import (
    AgentSkill,
    AgentSkillsProvider,
    InMemoryAgentSkillSource,
    skill_wire,
)
from omnigent.runner.session_init_protocol import SESSION_INIT_PAYLOAD_KEY
from omnigent.server.project_text_refresh import _push_text
from omnigent.server.session_instructions import (
    register_session_instructions_provider,
    with_session_instructions,
)
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _agent_project

pytestmark = pytest.mark.asyncio

DEPLOY = AgentSkill("deploy", {"SKILL.md": "---\nname: deploy\n---\nShip it.\n"})


@pytest.fixture
def source() -> Iterator[InMemoryAgentSkillSource]:
    held = InMemoryAgentSkillSource()
    previous = agent_skills_module.agent_skill_source()
    agent_skills_module.set_agent_skill_source(held)
    try:
        yield held
    finally:
        agent_skills_module.set_agent_skill_source(previous)


def _register(client: Any) -> list[Any]:
    factory = client._transport.app.state.factory
    return [
        register_session_instructions_provider(OmniGuidanceProvider(factory)),
        register_session_instructions_provider(AgentSkillsProvider(factory)),
        register_session_instructions_provider(FactoryInstructionsProvider(factory)),
    ]


def _session(db_uri: str, project_id: str | None, labels: dict[str, str] | None = None) -> Any:
    return SqlAlchemyConversationStore(db_uri).create_conversation(
        title="Session", agent_id=IDENTITY_AGENT_ID, project_id=project_id, labels=labels or {}
    )


async def _init(conversation: Any) -> dict[str, Any]:
    body = await with_session_instructions({SESSION_INIT_PAYLOAD_KEY: {}}, conversation)
    envelope = body[SESSION_INIT_PAYLOAD_KEY]
    assert isinstance(envelope, dict)
    return envelope


async def test_every_session_on_an_active_agent_gets_its_current_skills(
    client_for: Any,  # noqa: F811
    db_uri: str,
    source: InMemoryAgentSkillSource,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        thread = _session(db_uri, project_id)
        # While inactive the agent's sessions get an empty list, which clears stale skills.
        assert (await _init(thread))["agent_skills"] == []
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text

        role = _session(db_uri, project_id, {PROJECT_IDENTITY_LABEL_KEY: "lead"})
        assert (await _init(thread))["agent_skills"] == []
        source.put(project_id, DEPLOY)
        for conversation in (thread, role):
            assert (await _init(conversation))["agent_skills"] == [skill_wire(DEPLOY)]

        # A new session after a delete starts without the deleted skill.
        source.delete(project_id, "deploy")
        assert (await _init(_session(db_uri, project_id)))["agent_skills"] == []

        # Sessions elsewhere get no field, so the runner leaves their folders alone.
        other = SqlAlchemyProjectStore(db_uri).create(
            uuid.uuid4().hex, name="Plain", user_id=ALICE
        )
        assert "agent_skills" not in await _init(_session(db_uri, other.id))
        assert "agent_skills" not in await _init(_session(db_uri, None))
    finally:
        for undo in unregister:
            undo()


async def test_a_failed_skill_read_keeps_the_runners_skills(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    class _Broken:
        def skills(self, project_id: str) -> list[AgentSkill]:
            raise RuntimeError("store down")

    client = client_for("factory")
    unregister = _register(client)
    previous = agent_skills_module.agent_skill_source()
    agent_skills_module.set_agent_skill_source(_Broken())
    try:
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text

        envelope = await _init(_session(db_uri, project_id))

        assert "agent_skills" not in envelope
        assert isinstance(envelope["session_instructions"], str)
    finally:
        agent_skills_module.set_agent_skill_source(previous)
        for undo in unregister:
            undo()


async def test_the_push_carries_the_skills_with_the_text(
    client_for: Any,  # noqa: F811
    db_uri: str,
    source: InMemoryAgentSkillSource,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"saved": True})

    runner = httpx.AsyncClient(transport=httpx.MockTransport(record), base_url="http://runner")
    try:
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        source.put(project_id, DEPLOY)
        thread = _session(db_uri, project_id)

        await _push_text(thread, runner, generation=1, timeout=5)

        [request] = requests
        assert request.url.path == f"/v1/sessions/{thread.id}/instructions"
        body = json.loads(request.content)
        assert body["agent_skills"] == [skill_wire(DEPLOY)]
        assert isinstance(body["session_instructions"], str)
    finally:
        await runner.aclose()
        for undo in unregister:
            undo()
