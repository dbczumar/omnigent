"""A quick answer in an Omni Agent's chat ends with the answer, never a line about tracking it.

The turn is what the server sends the model: the front desk's launch text and the skill the
"Here" mode loads. No model runs here, so this is the strongest check the server can make
on the text a quick answer is given; the e2e test covers the request Claude Code sends.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents.guidance import HERE_OVERRIDE, OMNI_GUIDANCE, TRACK_OVERRIDE
from omnigent.omni_agents.system_skills import SYSTEM_SKILLS_DIR, load_system_skill
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.omni_guidance import assert_lives_in, flat
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio

#: The closing line a quick answer used to get, which told the person how to track it.
TRAILER_PHRASES = ("Happy to help!", "Nothing to keep track of", 'say "track this"')


async def test_a_quick_answer_turn_is_told_to_end_with_the_answer(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        chat = _session(db_uri, project_id, ALICE)
        conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
            chat[ORCHESTRATION_SOURCE_HEADER]
        )
        assert conversation is not None
        launch = flat(current_session_instructions(conversation) or "")

        # The "Here" mode is the only place a quick answer is decided, and it names its skill.
        assert "load the `omni-quick-answers` skill" in launch
        assert TRACK_OVERRIDE in launch and HERE_OVERRIDE in launch
        for phrase in TRAILER_PHRASES:
            assert phrase not in launch, phrase

        quick = flat(load_system_skill(SYSTEM_SKILLS_DIR / "omni-quick-answers").instructions)
        for phrase in TRAILER_PHRASES:
            assert phrase not in quick, phrase
        assert_lives_in("skill:omni-quick-answers", "Quick, read-only work")
        # Tracking is still the person's choice: "track this" sends the work to the board.
        assert_lives_in("skill:omni-quick-answers", '"track this"', "omni-hand-off")
        assert "Happy to help" not in flat(OMNI_GUIDANCE)
    finally:
        for stop in unregister:
            stop()
