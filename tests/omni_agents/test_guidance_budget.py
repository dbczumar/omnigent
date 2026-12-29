"""The guidance an Omni person chat loads on every turn stays within its character budget.

Measured through the real server app: the built-in Omni is activated and its owner's chat
gets its launch text from the same providers server startup registers. What's counted is
the fixed text every such chat carries: Omni's guidance and Factory's notice and board
guidance. The agent's mandate, a person's preferences, a role's instructions, project
instructions and skills vary per agent and person, so they aren't counted; procedures for
each mode live in the system skills, loaded only when needed.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.instructions import FactoryInstructionsProvider, mandate_block
from omnigent.omni_agents.guidance import OmniGuidanceProvider
from omnigent.omni_agents.preferences import OmniPreferencesInstructionsProvider
from omnigent.omni_agents.skill_tools import OmniSkillsInstructionsProvider
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.session_instructions import (
    current_session_instructions,
    register_session_instructions_provider,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

# The server fixtures this real-app measurement needs, as tests under tests/server get them.
from tests.server.conftest import *  # noqa: F403
from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import INSTRUCTIONS, _agent_project

pytestmark = pytest.mark.asyncio

#: The most characters of fixed guidance a person chat may load on every turn.
ALWAYS_LOADED_GUIDANCE_MAX_CHARS = 6_000


async def _always_loaded_guidance(client: Any, db_uri: str) -> dict[str, str]:
    """The fixed text the built-in Omni's owner chat launches with, by provider."""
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
    # The mandate is the agent's own rules, and varies per agent.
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
    assert launched.startswith(f"{omni.strip()}\n\n{factory_text.strip()}")
    return {"omni_guidance": omni.strip(), "factory_notice_and_board_guidance": factory_fixed}


@pytest.mark.xfail(
    strict=True,
    # Only the budget check may fail; a broken measurement must still fail the run.
    raises=AssertionError,
    reason=(
        "Omni's guidance still carries each mode's procedure; moving them into the system "
        "skills lands in a follow-up change, which turns this into a hard check."
    ),
)
async def test_always_loaded_guidance_fits_budget(
    client_for: Any,  # noqa: F811
    db_uri: str,
    record_property: Any,
) -> None:
    try:
        parts = await _always_loaded_guidance(client_for("factory"), db_uri)
    except AssertionError as error:
        pytest.fail(f"Couldn't measure the always-loaded guidance: {error}")
    # Joined as the launch joins provider texts.
    text = "\n\n".join(parts.values())
    sizes = ", ".join(f"{name} {len(part):,}" for name, part in parts.items())
    record_property("always_loaded_guidance_chars", len(text))
    print(f"always-loaded guidance: {len(text):,} characters ({sizes})")
    assert len(text) <= ALWAYS_LOADED_GUIDANCE_MAX_CHARS, (
        f"A person chat loads {len(text):,} characters of fixed guidance every turn "
        f"({sizes}), over the {ALWAYS_LOADED_GUIDANCE_MAX_CHARS:,} budget. Move a mode's "
        "procedure into its system skill and leave only when to load it."
    )
