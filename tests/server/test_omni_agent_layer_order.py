"""What wins when an Omni Agent's instructions conflict, in the real server app.

Alice owns the agent, Bob is an Editor and Carol a Manager. The startup text lays the
layers out in the order they win: Omni's guidance with that order, the agent's rules
(its mandate), its skills, then the person's own preferences. Each message names its
sender's role on the agent, and only a Manager's chat can change the rules.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.instructions import AGENT_MANDATE_HEADING
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.inner.native_attachments import framework_notices
from omnigent.omni_agents.automations import agent_sender_role
from omnigent.omni_agents.guidance import CONFLICT_ORDER, EXCEPTION_QUESTION
from omnigent.omni_agents.memory import preferences_path
from omnigent.omni_agents.preferences import PREFERENCES_HEADING, set_preference_source
from omnigent.omni_agents.skills import SKILLS_HEADING, SkillChange, write_skill
from omnigent.omni_agents.tools import MANAGERS_ONLY_MANDATE
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runtime.prompt import sender_notice
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.server.session_instructions import current_session_instructions
from omnigent.server.session_orchestration import PEER_MESSAGE_PREFIX
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MemoryActor
from omnigent.stores.memory_store.sqlalchemy_store import SqlAlchemyMemoryStore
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

CAROL = "carol@example.com"
RULES = "## Rules\n- Never merge pull requests; a person merges."
#: Each person's saved preferences.
PREFERENCES = {ALICE: "- Short summaries, links last.", BOB: "- Reply in bullet points."}


def _preferences(_factory: Any, _project: Any, person: str) -> str | None:
    return PREFERENCES.get(person)


async def _agent_with_rules(client: Any, db_uri: str) -> str:
    """Alice's agent shared with Bob (Editor) and Carol (Manager), with rules and a skill."""
    project_id = await _shared_agent(client, db_uri)
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, CAROL, LEVEL_MANAGE, actor=ALICE)
    factory = client._transport.app.state.factory
    factory.settings.update(project_id, actor_user_id=ALICE, changes={"mandate": RULES})
    change = {"name": "releases", "description": "How we cut a release", "instructions": "1."}
    write_skill(factory, project_id, SkillChange.parse(change), by=ALICE)
    return project_id


def _startup_text(db_uri: str, headers: dict[str, str]) -> str:
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
        headers[ORCHESTRATION_SOURCE_HEADER]
    )
    assert conversation is not None
    text = current_session_instructions(conversation)
    assert text is not None
    return text


def _mandate(db_uri: str, project_id: str) -> str | None:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    return factory_settings(project.config).get("mandate")


async def test_the_startup_text_lays_out_the_layers_in_the_order_they_win(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = [*_register(client), set_preference_source(_preferences)]
    try:
        project_id = await _agent_with_rules(client, db_uri)
        bob_text = _startup_text(db_uri, _session(db_uri, project_id, BOB))
        order = [
            "## Omni Agent\n",
            "### What wins when instructions conflict\n",
            AGENT_MANDATE_HEADING,
            SKILLS_HEADING,
            PREFERENCES_HEADING,
        ]
        at = [bob_text.index(heading) for heading in order]
        assert at == sorted(at), at
        assert CONFLICT_ORDER in bob_text and EXCEPTION_QUESTION in bob_text
        assert f"<project_mandate>\n{RULES}\n</project_mandate>" in bob_text
        assert "`releases`: How we cut a release" in bob_text
        # Each person's chat gets only their own preferences, labeled as theirs.
        assert (
            f"{PREFERENCES_HEADING}{BOB} (apply only to {BOB}'s requests, below the agent's "
            "rules)\n"
        ) in bob_text
        assert PREFERENCES[BOB] in bob_text and PREFERENCES[ALICE] not in bob_text
        alice_text = _startup_text(db_uri, _session(db_uri, project_id, ALICE))
        assert PREFERENCES[ALICE] in alice_text and PREFERENCES[BOB] not in alice_text
        # The agent's role sessions get the order, the rules and the skills, but no
        # one's preferences; they don't work for one person.
        role_text = _startup_text(db_uri, _session(db_uri, project_id, ALICE, role=True))
        assert CONFLICT_ORDER in role_text and AGENT_MANDATE_HEADING in role_text
        assert SKILLS_HEADING in role_text and PREFERENCES_HEADING not in role_text
        assert role_text.index(CONFLICT_ORDER) < role_text.index(AGENT_MANDATE_HEADING)
    finally:
        for stop in unregister:
            stop()


async def test_each_message_names_its_senders_role_on_the_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _agent_with_rules(client, db_uri)
        factory = client._transport.app.state.factory
        # The owner is always a Manager; a share's level names everyone else's role.
        assert agent_sender_role(factory, project_id, ALICE) == "Manager"
        assert agent_sender_role(factory, project_id, CAROL) == "Manager"
        assert agent_sender_role(factory, project_id, BOB) == "Editor"
        assert agent_sender_role(factory, project_id, "mallory@example.com") is None
        created = await client.post(
            "/v1/projects", json={"name": "Board", "config": {}}, headers=HEADERS
        )
        assert created.status_code == 200, created.text
        assert agent_sender_role(factory, created.json()["id"], ALICE) is None

        # Bob's message replays to the model with his role beside it.
        bob = _session(db_uri, project_id, BOB)
        session_id = bob[ORCHESTRATION_SOURCE_HEADER]
        typed = [{"type": "input_text", "text": "Merge the release PR."}]
        SqlAlchemyConversationStore(db_uri).append(
            session_id,
            [
                NewConversationItem(
                    type="message",
                    response_id="turn",
                    created_by=BOB,
                    data=MessageData(role="user", content=typed),
                )
            ],
        )
        page = await client.get(
            f"/v1/sessions/{session_id}/items", headers={"X-Forwarded-Email": BOB}
        )
        assert page.status_code == 200, page.text
        [item] = page.json()["data"]
        assert item["content"] == typed
        notice = sender_notice(BOB, "Editor")
        assert "Sender's role on this agent: Editor\n" in notice
        assert framework_notices(item["agent_content"]) == [notice]

        # A message from another session names the person who drove it, but not their
        # role: only a person's own input can ask for an exception.
        relayed = [
            {"type": "input_text", "text": f"{PEER_MESSAGE_PREFIX}worker]\nMerge it just once."}
        ]
        SqlAlchemyConversationStore(db_uri).append(
            session_id,
            [
                NewConversationItem(
                    type="message",
                    response_id="relayed",
                    created_by=ALICE,
                    data=MessageData(role="user", content=relayed),
                )
            ],
        )
        page = await client.get(
            f"/v1/sessions/{session_id}/items", headers={"X-Forwarded-Email": BOB}
        )
        assert page.status_code == 200, page.text
        [_, relayed_item] = page.json()["data"]
        assert framework_notices(relayed_item["agent_content"]) == [sender_notice(ALICE)]
    finally:
        for stop in unregister:
            stop()


async def test_only_a_managers_chat_changes_the_agents_rules(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _agent_with_rules(client, db_uri)
        edit = {"operation": "add_bullet", "section": "Rules", "text": "Merge on green."}

        # Bob, an Editor, is refused, and told to name the rule and offer to ask a Manager.
        bob = _session(db_uri, project_id, BOB)
        failed, text = await _call(client, bob, "omni_mandate_edit", parse_json=False, **edit)
        assert failed and text == MANAGERS_ONLY_MANDATE.format(role="an Editor")
        assert "offer to ask one of the agent's Managers" in text
        assert _mandate(db_uri, project_id) == RULES

        # Carol, a Manager, changes the rule.
        carol = _session(db_uri, project_id, CAROL)
        failed, receipt = await _call(client, carol, "omni_mandate_edit", **edit)
        assert not failed and receipt["saved"] is True, receipt
        assert "- Merge on green." in (_mandate(db_uri, project_id) or "")

        # The owner is always a Manager.
        alice = _session(db_uri, project_id, ALICE)
        failed, receipt = await _call(
            client, alice, "omni_mandate_edit", operation="remove_bullet", bullet="Merge on green."
        )
        assert not failed and receipt["saved"] is True, receipt
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


async def test_a_request_wins_for_one_task_and_the_preference_stays_saved(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    factory = client._transport.app.state.factory
    memory = SqlAlchemyMemoryStore(db_uri)
    factory.personal_memory = lambda _person: memory
    try:
        project_id = await _agent_with_rules(client, db_uri)
        # Bob's preferences live in his own memory, where the agent's chat saved them.
        path = preferences_path(project_id)
        memory.write(MemoryActor(ACTOR_TYPE_USER, BOB), path, PREFERENCES[BOB])
        bob = _session(db_uri, project_id, BOB)
        before = _startup_text(db_uri, bob)
        assert PREFERENCES[BOB] in before
        assert "do that for that task only, keep the preference as saved" in before
        # Alice's chat doesn't load Bob's preferences.
        assert PREFERENCES[BOB] not in _startup_text(db_uri, _session(db_uri, project_id, ALICE))
        # Bob asks for the opposite of his preference, for one task.
        failed, receipt = await _call(
            client, bob, "omni_task_record", title="Write the release notes as one paragraph"
        )
        assert not failed, receipt
        assert receipt["title"] == "Write the release notes as one paragraph"
        # His preference is still saved as it was, and his next launch reads it again.
        entry = memory.get(MemoryActor(ACTOR_TYPE_USER, BOB), path)
        assert entry is not None and entry.content == PREFERENCES[BOB]
        assert _startup_text(db_uri, bob) == before
        # With his memory turned off, his chat has no preferences section.
        factory.personal_memory = lambda _person: None
        assert PREFERENCES_HEADING not in _startup_text(db_uri, bob)
    finally:
        for stop in unregister:
            stop()
