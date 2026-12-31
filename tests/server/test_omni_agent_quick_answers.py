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
from tests._helpers.omni_guidance import assert_lives_in, flat, skill_text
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


async def test_a_plain_question_is_answered_inline_and_a_late_helper_adds_little() -> None:
    # A question or lookup the agent can answer itself needs no helper; only slow multi-source
    # work does, so the skill no longer sends every quick answer through one.
    quick = skill_text("omni-quick-answers")
    assert "Run the work through a helper" not in quick
    assert_lives_in(
        "skill:omni-quick-answers",
        "Answer a question, advice or a lookup you can answer yourself in your reply, "
        "with no helper",
        "only for slow work that reads several sources",
    )
    assert "helper" not in flat(OMNI_GUIDANCE)

    # Work that reports after the answer says only what's new, and never repeats it.
    assert_lives_in(
        "skill:omni-quick-answers",
        "A helper or background command that reports after you've answered",
        "Never repeat or reword the answer you already gave",
    )


async def test_a_wake_up_the_person_never_saw_is_never_mentioned_to_them() -> None:
    # A background command's finish wakes the chat with a hidden notice; a reply about
    # "that notice" or "an earlier wait step" reads as nonsense to the person.
    assert_lives_in(
        "skill:omni-quick-answers",
        "wakes you with a wake-up notice the person never sees",
        "Never mention the notice, a wake-up or a wait step",
    )
    # A long job kept in the chat may never load the skill, so every reply holds the line.
    assert "task numbers, wake-up notices or other internals" in flat(OMNI_GUIDANCE)
    # Saying nothing never swallows the job's own result.
    assert_lives_in(
        "skill:omni-quick-answers",
        "A finished job's result is always new: say it, even if you said it was running",
    )


async def test_a_question_sent_while_work_runs_gets_its_own_answer_first() -> None:
    # A quick factual question mid-job once got only a status line on the job, though the
    # agent had looked the answer up.
    assert_lives_in(
        "skill:omni-quick-answers",
        "A message the person sends while your work runs gets its own direct answer first",
        "with anything you looked up for it",
        "then at most one line on the work",
    )


async def test_small_inline_work_runs_in_the_foreground_without_meanwhile_narration() -> None:
    # A small change done in the chat once ran as a background task, leaving an orphan
    # "Meanwhile I'll write the project." line and a harness completion row in the chat.
    assert_lives_in(
        "skill:omni-quick-answers",
        "Do a small change here in the foreground, not as a background task",
        "don't narrate work running behind you",
        'no "Meanwhile I\'ll …" or "while that runs" lines',
        "Say what you did once it's done",
    )
    # The always-loaded guidance never invites a "meanwhile" line for chat work.
    assert "meanwhile i'll" not in flat(OMNI_GUIDANCE).lower()
