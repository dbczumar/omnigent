# Guards Omni Agent skill delivery on the server: every agent session's init and push carry them.
"""An agent's skills reach the init and the pushed update of every session on its project."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import httpx
import pytest

from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.omni_agents import skill_delivery as agent_skills_module
from omnigent.omni_agents.guidance import OmniGuidanceProvider
from omnigent.omni_agents.skill_delivery import AgentSkillsProvider, push_agent_skill_changes
from omnigent.omni_agents.system_skills import SYSTEM_SKILL_NAMES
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

DEPLOY = {"description": "Ship a release.", "instructions": "Ship it."}


async def _put_skill(client: Any, project_id: str) -> None:
    saved = await client.put(
        f"/v1/omni-agents/{project_id}/skills/deploy", json=DEPLOY, headers=HEADERS
    )
    assert saved.status_code == 200, saved.text


def _own(skills: Any) -> list[Any]:
    """The agent's own skills in the wire list, without Omnigent's system skills."""
    return [skill for skill in skills if skill["name"] not in SYSTEM_SKILL_NAMES]


def _deploy_wire(skills: Any) -> None:
    [skill] = _own(skills)
    assert skill["name"] == "deploy"
    assert set(skill["files"]) == {"SKILL.md"}
    assert "Ship a release." in skill["files"]["SKILL.md"]
    assert "Ship it." in skill["files"]["SKILL.md"]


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
        assert _own((await _init(thread))["agent_skills"]) == []
        await _put_skill(client, project_id)
        for conversation in (thread, role):
            _deploy_wire((await _init(conversation))["agent_skills"])
        # Omnigent's system skills go to the person's chat, not to role sessions.
        assert {s["name"] for s in (await _init(thread))["agent_skills"]} >= SYSTEM_SKILL_NAMES
        assert _own((await _init(role))["agent_skills"]) == (await _init(role))["agent_skills"]

        # A new session after a delete starts without the deleted skill.
        deleted = await client.delete(
            f"/v1/omni-agents/{project_id}/skills/deploy", headers=HEADERS
        )
        assert deleted.status_code == 200, deleted.text
        assert _own((await _init(_session(db_uri, project_id)))["agent_skills"]) == []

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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(factory: Any, project_id: str) -> list[Any]:
        raise RuntimeError("store down")

    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        monkeypatch.setattr(agent_skills_module, "read_skills", broken)

        envelope = await _init(_session(db_uri, project_id))

        assert "agent_skills" not in envelope
        assert isinstance(envelope["session_instructions"], str)
    finally:
        for undo in unregister:
            undo()


async def test_a_store_change_pushes_to_the_agents_running_sessions(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    pushed: list[str] = []
    done = asyncio.Event()

    def record(_app: Any, project: Any) -> None:
        pushed.append(project.id)
        done.set()

    monkeypatch.setattr(agent_skills_module, "agent_skills_changed", record)
    stop = push_agent_skill_changes(app, asyncio.get_running_loop())
    try:
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text

        # The route writes on a worker thread; the push still runs on this loop.
        await _put_skill(client, project_id)
        await asyncio.wait_for(done.wait(), timeout=5)

        assert pushed == [project_id]
    finally:
        stop()


async def test_the_push_carries_the_skills_with_the_text(
    client_for: Any,  # noqa: F811
    db_uri: str,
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
        await _put_skill(client, project_id)
        thread = _session(db_uri, project_id)

        await _push_text(thread, runner, generation=1, timeout=5)

        [request] = requests
        assert request.url.path == f"/v1/sessions/{thread.id}/instructions"
        body = json.loads(request.content)
        _deploy_wire(body["agent_skills"])
        assert isinstance(body["session_instructions"], str)
    finally:
        await runner.aclose()
        for undo in unregister:
            undo()
