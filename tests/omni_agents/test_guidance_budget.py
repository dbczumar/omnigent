"""Omni's own guidance, loaded on every turn of a person chat, stays within its budget.

Measured through the real server app: the built-in Omni is activated and its owner's chat
gets its launch text from the same providers server startup registers. What's counted is
Omni's fixed text, ``OMNI_GUIDANCE`` and the parts Omni adds to it every turn. Factory's
notice and board guidance have a budget of their own, so they're only reported here. The
agent's mandate, a person's preferences, a role's instructions, project instructions and
skills vary per agent and person, so they aren't counted; procedures for each mode live
in the system skills, loaded only when needed.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.instructions import (
    MACHINE_NOTES_RULE,
    FactoryInstructionsProvider,
    mandate_block,
)
from omnigent.omni_agents.guidance import (
    EMPTY_DESCRIPTION_NOTE,
    NEW_AGENT_GUIDANCE,
    OmniGuidanceProvider,
)
from omnigent.omni_agents.preferences import OmniPreferencesInstructionsProvider
from omnigent.omni_agents.skill_tools import OmniSkillsInstructionsProvider
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.omni_agents import OmniAgentService
from omnigent.server.session_instructions import (
    current_session_instructions,
    register_session_instructions_provider,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

# The server fixtures this real-app measurement needs, as tests under tests/server get them.
from tests.server.conftest import *  # noqa: F403
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import INSTRUCTIONS, _agent_project

pytestmark = pytest.mark.asyncio

#: The most characters of Omni's own fixed guidance a person chat may load on every turn.
ALWAYS_LOADED_GUIDANCE_MAX_CHARS = 6_000


async def _always_loaded_guidance(client: Any, db_uri: str) -> tuple[str, str]:
    """Omni's fixed text the built-in Omni's owner chat launches with, and Factory's."""
    factory = client._transport.app.state.factory
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    thread = _agent_in(db_uri, project_id)
    chat = SqlAlchemyConversationStore(db_uri).get_conversation(
        thread[ORCHESTRATION_SOURCE_HEADER]
    )
    assert chat is not None

    omni = OmniGuidanceProvider(factory).current_instructions(chat)
    factory_text = FactoryInstructionsProvider(factory).current_instructions(chat)
    assert omni and factory_text
    # Factory's part, reported for information: its fixed text without the agent's mandate.
    mandate = mandate_block(INSTRUCTIONS, agent=True)
    assert "\n\n" + mandate in factory_text
    factory_fixed = factory_text.replace("\n\n" + mandate, "", 1).strip()

    # The same text the chat really launches with, from every provider startup registers.
    providers = [
        OmniGuidanceProvider(factory),
        FactoryInstructionsProvider(factory),
        OmniSkillsInstructionsProvider(factory),
        OmniPreferencesInstructionsProvider(factory),
    ]
    unregister = [register_session_instructions_provider(provider) for provider in providers]
    try:
        launched = current_session_instructions(chat) or ""
    finally:
        for undo in unregister:
            undo()
    # The Omni block measured is the one the chat really gets, ahead of everything else.
    assert launched.startswith(f"{omni.strip()}\n\n")
    return omni.strip(), factory_fixed


async def test_always_loaded_guidance_fits_budget(
    client_for: Any,  # noqa: F811
    db_uri: str,
    record_property: Any,
) -> None:
    try:
        omni, factory_fixed = await _always_loaded_guidance(client_for("factory"), db_uri)
    except AssertionError as error:
        pytest.fail(f"Couldn't measure the always-loaded guidance: {error}")
    record_property("always_loaded_guidance_chars", len(omni))
    record_property("factory_fixed_guidance_chars", len(factory_fixed))
    print(f"Omni's always-loaded guidance: {len(omni):,} characters")
    # Not asserted here: Factory's notice and board guidance are budgeted on their own.
    print(f"Factory notice and board guidance (not counted): {len(factory_fixed):,} characters")
    assert len(omni) <= ALWAYS_LOADED_GUIDANCE_MAX_CHARS, (
        f"A person chat loads {len(omni):,} characters of Omni's fixed guidance every turn, "
        f"over the {ALWAYS_LOADED_GUIDANCE_MAX_CHARS:,} budget. Move a mode's procedure "
        "into its system skill and leave only when to load it."
    )


#: The most a new agent's first chat may load. Its naming step, with the name and description
#: a person's naming at send sets, is the longest the first chat gets.
NEW_AGENT_FIRST_CHAT_MAX_CHARS = 5_850

#: A realistic name and one-line description, as a model writes them for a first naming.
WORST_NAME = "Flaky Test Fixer"
WORST_DESCRIPTION = (
    "Finds flaky tests in the nightly run, fixes what it can, and reports the result."
)
assert len(WORST_DESCRIPTION) == 80


@pytest.mark.parametrize(
    "first_chat",
    [
        # The worst cases: a name and look the first message or the person gave it.
        "named_at_send",
        "name_and_icon_chosen",
        # An agent made with nothing picked, whose first turn names it.
        "no_name",
    ],
)
async def test_a_new_agents_first_chat_fits_budget(
    first_chat: str,
    client_for: Any,  # noqa: F811
    db_uri: str,
    record_property: Any,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    body: dict[str, Any] = {}
    if first_chat == "name_and_icon_chosen":
        body = {"chosen_name": WORST_NAME, "icon": "rivet", "description": WORST_DESCRIPTION}
    created = await client.post("/v1/omni-agents", headers=HEADERS, json=body)
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    if first_chat == "named_at_send":
        # What the first message's naming sets, before the agent's own first turn.
        named = OmniAgentService(factory.project_store).name_at_send(
            ALICE, agent_id, name=WORST_NAME, icon="rivet", description=WORST_DESCRIPTION
        )
        assert named is not None
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    thread = _agent_in(db_uri, agent_id)
    chat = SqlAlchemyConversationStore(db_uri).get_conversation(
        thread[ORCHESTRATION_SOURCE_HEADER]
    )
    assert chat is not None

    omni = (OmniGuidanceProvider(factory).current_instructions(chat) or "").strip()
    # Before its mandate is written too, the agent keeps the machine's storage notes to itself.
    assert MACHINE_NOTES_RULE in (
        FactoryInstructionsProvider(factory).current_instructions(chat) or ""
    )
    # Measured only while the naming step is really there. The naming step also sets the
    # description, so the empty-description note isn't added on top of it.
    assert omni.startswith(NEW_AGENT_GUIDANCE)
    assert EMPTY_DESCRIPTION_NOTE not in omni
    record_property(f"new_agent_first_chat_{first_chat}_chars", len(omni))
    print(f"A new agent's first chat ({first_chat}): {len(omni):,} characters")
    assert len(omni) <= NEW_AGENT_FIRST_CHAT_MAX_CHARS, (
        f"A new agent's first chat ({first_chat}) loads {len(omni):,} characters of Omni's "
        f"fixed guidance, over the {NEW_AGENT_FIRST_CHAT_MAX_CHARS:,} budget."
    )
