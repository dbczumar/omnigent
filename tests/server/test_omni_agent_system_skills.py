"""Omnigent's read-only system skills reach an Omni Agent's person chat, and nobody edits them.

Runs through the real server app: the session init a runner receives, the runner's skill
writer for the folders Claude and Codex watch, the Factory MCP gateway the agent's tools
use, and the skill routes people call.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from omnigent.omni_agents.skill_delivery import AgentSkillsProvider
from omnigent.omni_agents.skill_tools import OmniSkillTools
from omnigent.omni_agents.skills import SKILL_FILE, read_skills
from omnigent.omni_agents.system_skills import (
    SYSTEM_SKILL_NAMES,
    SYSTEM_SKILL_REFUSAL,
    system_skill,
)
from omnigent.runner.agent_skills import (
    forget_agent_skills,
    register_agent_skill_dir,
    remember_agent_skills,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runner.session_init_protocol import SESSION_INIT_PAYLOAD_KEY
from omnigent.server.session_instructions import (
    register_session_instructions_provider,
    with_session_instructions,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio

HAND_OFF = "omni-hand-off"


@pytest.fixture
def app_client(client_for: Any) -> Any:  # noqa: F811
    client = client_for("factory")
    factory = client._transport.app.state.factory
    unregister = [
        *_register(client),
        register_session_instructions_provider(AgentSkillsProvider(factory)),
        factory.register_tool_provider(OmniSkillTools(factory)),
    ]
    yield client
    for stop in unregister:
        stop()


async def _active_agent(client: Any, db_uri: str) -> str:
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    return project_id


async def _offered(db_uri: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
        headers[ORCHESTRATION_SOURCE_HEADER]
    )
    assert conversation is not None
    body = await with_session_instructions({SESSION_INIT_PAYLOAD_KEY: {}}, conversation)
    envelope = body[SESSION_INIT_PAYLOAD_KEY]
    assert isinstance(envelope, dict)
    return envelope["agent_skills"]


async def test_a_person_chat_is_offered_the_system_skills_in_both_harness_folders(
    app_client: Any, db_uri: str, tmp_path: Path
) -> None:
    project_id = await _active_agent(app_client, db_uri)
    chat = _session(db_uri, project_id, ALICE)
    role = _session(db_uri, project_id, ALICE, role=True)

    offered = await _offered(db_uri, chat)

    by_name = {skill["name"]: skill for skill in offered}
    assert set(by_name) >= SYSTEM_SKILL_NAMES
    hand_off = system_skill(HAND_OFF)
    assert hand_off is not None
    assert by_name[HAND_OFF]["files"] == hand_off.files
    assert by_name[HAND_OFF]["files"][SKILL_FILE].startswith(f"---\nname: {HAND_OFF}\n")
    # Role sessions on the agent's board work from their own guidance.
    assert not {skill["name"] for skill in await _offered(db_uri, role)} & SYSTEM_SKILL_NAMES

    # The runner writes them where each harness looks: Claude's added dir and Codex's home.
    session_id = f"system-skills-{uuid.uuid4().hex}"
    claude_root = tmp_path / "bridge" / "omni-agent-skills" / ".claude" / "skills"
    codex_root = tmp_path / "codex-home" / "skills"
    try:
        remember_agent_skills(session_id, offered)
        register_agent_skill_dir(session_id, "claude-native", claude_root)
        register_agent_skill_dir(session_id, "codex-native", codex_root)
        for root in (claude_root, codex_root):
            for name in SYSTEM_SKILL_NAMES:
                written = (root / name / SKILL_FILE).read_text(encoding="utf-8")
                assert written.startswith(f"---\nname: {name}\n")
    finally:
        forget_agent_skills(session_id)


async def test_the_agents_tools_read_system_skills_but_never_change_them(
    app_client: Any, db_uri: str
) -> None:
    client = app_client
    project_id = await _active_agent(client, db_uri)
    factory = client._transport.app.state.factory
    refusal = SYSTEM_SKILL_REFUSAL.format(name=HAND_OFF)

    for headers in (
        _session(db_uri, project_id, ALICE),
        _session(db_uri, project_id, ALICE, role=True),
    ):
        failed, listed = await _call(client, headers, "omni_skill_list")
        assert not failed, listed
        assert {skill["name"] for skill in listed["system_skills"]} == SYSTEM_SKILL_NAMES
        assert listed["skills"] == []

        failed, read = await _call(client, headers, "omni_skill_read", name=HAND_OFF)
        assert not failed, read
        assert read["read_only"] is True and "## Other agents" in read["instructions"]

        failed, text = await _call(
            client,
            headers,
            "omni_skill_write",
            name=HAND_OFF,
            description="Mine now",
            instructions="Do it my way.",
        )
        assert failed and text == refusal, text
        failed, text = await _call(client, headers, "omni_skill_delete", name=HAND_OFF)
        assert failed and text == refusal, text
    assert read_skills(factory, project_id) == []


async def test_a_manager_cannot_replace_or_delete_a_system_skill_through_the_routes(
    app_client: Any, db_uri: str
) -> None:
    client = app_client
    project_id = await _active_agent(client, db_uri)
    route = f"/v1/omni-agents/{project_id}/skills/{HAND_OFF}"

    replaced = await client.put(
        route, json={"description": "Mine now", "instructions": "Do it my way."}, headers=HEADERS
    )
    assert replaced.status_code == 403, replaced.text
    assert SYSTEM_SKILL_REFUSAL.format(name=HAND_OFF) in replaced.text
    deleted = await client.delete(route, headers=HEADERS)
    assert deleted.status_code == 403, deleted.text

    assert read_skills(client._transport.app.state.factory, project_id) == []
    # The chat is still offered the shipped text.
    offered = await _offered(db_uri, _session(db_uri, project_id, ALICE))
    [hand_off] = [skill for skill in offered if skill["name"] == HAND_OFF]
    assert "Do it my way." not in hand_off["files"][SKILL_FILE]
