"""The whole startup text an Omni Agent's front lead and its Lead launch with, measured.

Runs in the real server app with the instruction providers registered as startup
registers them, and fills every part to its usual largest: a mandate at its target,
a full working-state checkpoint, a page of shared memory entries, a few skills and a
person's preferences.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.beta.memory import WORKING_STATE_GUIDANCE_BYTES, ProjectMemory
from omnigent.factory.beta.store import SqlAlchemyBetaFactoryStore
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, api_identity_id
from omnigent.omni_agents.mandate_edits import MANDATE_TARGET_BYTES
from omnigent.omni_agents.preferences import set_preference_source
from omnigent.omni_agents.skills import SkillChange, write_skill
from omnigent.omni_agents.startup_text import STARTUP_TEXT_BUDGET_TOKENS, startup_text_size
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.factory._beta_helpers import FakeClock
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio


SKILL_COUNT = 5
#: A person's preferences at a generous size; the store that keeps them comes later.
_PREFERENCES = "\n".join(f"- Preference {n}: short summaries, links last." for n in range(30))


def _mandate_at_target() -> str:
    rules = [f"- Standing rule {n}: " + "keep the release train moving " * 2 for n in range(200)]
    text = "## Rules\n"
    for rule in rules:
        if len((text + rule + "\n").encode()) > MANDATE_TARGET_BYTES:
            break
        text += rule + "\n"
    return text.rstrip("\n")


async def test_front_lead_and_lead_startup_text_is_measured(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        factory = client._transport.app.state.factory
        factory.start_beta_hooks()
        factory.settings.update(
            project_id, actor_user_id=ALICE, changes={"mandate": _mandate_at_target()}
        )
        # A store on a fake clock, so seeding a page of entries stays under the write rate.
        clock = FakeClock()
        memory = ProjectMemory(
            SqlAlchemyBetaFactoryStore(db_uri, gate=factory.beta_open, clock=clock), project_id
        )
        memory.write(
            f"/identities/{api_identity_id(LEAD_IDENTITY_UUID)}/working-state",
            "Waiting on the certificate renewal review. " * 300,
        )
        for number in range(40):
            clock.now += 1
            memory.write(f"/project/decisions/2026-12-{number:02d}", f"Decision {number}.")

        for number in range(SKILL_COUNT):
            change = SkillChange.parse(
                {
                    "name": f"skill-{number}",
                    "description": "Procedure step. " * 12,
                    "instructions": "1. Do it.",
                }
            )
            write_skill(factory, project_id, change, by=ALICE)
        unregister.append(set_preference_source(lambda *_: _PREFERENCES))

        conversations = SqlAlchemyConversationStore(db_uri)
        front_id = _agent_in(db_uri, project_id)[ORCHESTRATION_SOURCE_HEADER]
        front = conversations.get_conversation(front_id)
        assert front is not None
        lead_id = _agent_in(db_uri, project_id)[ORCHESTRATION_SOURCE_HEADER]
        conversations.set_labels(lead_id, {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID})
        assert factory.identities.set_active_session(
            project_id, LEAD_IDENTITY_UUID, lead_id, expected=None
        )
        lead = conversations.get_conversation(lead_id)
        assert lead is not None

        reports = {}
        for name, session in (("front lead", front), ("Lead", lead)):
            text = current_session_instructions(session)
            assert text is not None
            size = startup_text_size(text)
            reports[name] = size
            print(f"\n{name} startup text\n{size.summary()}")

        front_size, lead_size = reports["front lead"], reports["Lead"]
        # The order in which the layers win when they conflict: the agent's rules, then
        # its skills, then the person's own preferences, which only their chat gets.
        assert list(front_size.parts) == [
            "omni_guidance",
            "factory_notice",
            "mandate",
            "memory_index",
            "board_guidance",
            "skills",
            "preferences",
        ]
        assert list(lead_size.parts) == [
            "omni_guidance",
            "factory_notice",
            "mandate",
            "role_instructions",
            "working_state",
            "memory_index",
            "board_guidance",
            "skills",
        ]
        mandate_bytes = front_size.parts["mandate"][0]
        # The part also holds the agent-rules preamble and its tags, about 1.5 KB.
        assert MANDATE_TARGET_BYTES < mandate_bytes < MANDATE_TARGET_BYTES + 2_000
        assert lead_size.parts["working_state"][0] <= WORKING_STATE_GUIDANCE_BYTES
        for size in reports.values():
            assert not size.over_budget, size.summary()
            assert size.estimated_tokens <= STARTUP_TEXT_BUDGET_TOKENS
    finally:
        for stop in unregister:
            stop()


async def test_a_persons_chat_with_an_agent_gets_the_shared_memory_index(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """The chat has no role, but reads the agent's shared memory the way its roles do."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        factory = client._transport.app.state.factory
        factory.start_beta_hooks()
        memory = ProjectMemory(
            SqlAlchemyBetaFactoryStore(db_uri, gate=factory.beta_open), project_id
        )
        memory.write("/project/resources/release-calendar", "Releases ship on Thursdays.")

        conversations = SqlAlchemyConversationStore(db_uri)
        chat = conversations.get_conversation(
            _agent_in(db_uri, project_id)[ORCHESTRATION_SOURCE_HEADER]
        )
        assert chat is not None
        text = current_session_instructions(chat)
        assert text is not None
        assert "/project/resources/release-calendar" in text
        assert "memory_read" in text
        assert "memory_index" in startup_text_size(text).parts
    finally:
        for stop in unregister:
            stop()
