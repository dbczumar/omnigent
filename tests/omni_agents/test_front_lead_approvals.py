"""What a person's chat with an Omni Agent says when a call needs approval.

A call that needs approval shows one approval card the person answers in the chat, so the
chat never tells the person to run anything. A long job is handed off, and the reply says
where its approval will appear.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from omnigent.omni_agents import unprompted
from omnigent.omni_agents.guidance import (
    OMNI_GUIDANCE,
    REQUESTER_STEPS_GUIDANCE,
    ROLE_OMNI_GUIDANCE,
)
from omnigent.omni_agents.system_skills import SYSTEM_SKILL_NAMES
from omnigent.stores.conversation_store import SCHEDULED_TASK_RUN_LABEL_KEY
from tests._helpers.omni_guidance import flat, skill_text

# Wording that hands the person a command to run: a `!` shell line, "run it yourself", or
# a paste or terminal step. Each is a way the front lead could send the person to do the work.
COMMAND_HANDOFF_PATTERNS = [
    re.compile(r"`!\s"),
    re.compile(r"\brun (it|this|that) yourself\b", re.IGNORECASE),
    re.compile(r"\byou (can |could |may |will |should )?(run|paste|execute)\b", re.IGNORECASE),
    re.compile(r"\bpaste (it|this|the|that|the command)\b", re.IGNORECASE),
    re.compile(r"\bin (your|a) (terminal|shell)\b", re.IGNORECASE),
    re.compile(r"\b(copy|paste) (and|&) run\b", re.IGNORECASE),
]


def _front_lead_texts() -> dict[str, str]:
    """Every instruction a person's chat gets: the always-loaded guidance and each skill."""
    texts = {
        "OMNI_GUIDANCE": flat(OMNI_GUIDANCE),
        "ROLE_OMNI_GUIDANCE": flat(ROLE_OMNI_GUIDANCE),
        "REQUESTER_STEPS_GUIDANCE": flat(REQUESTER_STEPS_GUIDANCE),
    }
    texts.update({f"skill:{name}": skill_text(name) for name in SYSTEM_SKILL_NAMES})
    return texts


@pytest.mark.parametrize("source", sorted(_front_lead_texts()))
def test_no_front_lead_instruction_tells_the_person_to_run_a_command(source: str) -> None:
    text = _front_lead_texts()[source]
    hits = [
        match.group(0)
        for pattern in COMMAND_HANDOFF_PATTERNS
        if (match := pattern.search(text)) is not None
    ]
    assert not hits, f"{source} tells the person to run a command: {hits}"


def test_the_refusal_that_sent_people_to_a_shell_is_gone() -> None:
    # The server no longer answers a prompt with a refusal, so no hand-off line is left to
    # repeat to a person, and nothing tells the chat it "can't wait" for an approval.
    assert not hasattr(unprompted, "FRONT_LEAD_HAND_OFF_MESSAGE")
    assert "can't stop to wait" not in flat(OMNI_GUIDANCE)
    assert "never waits on an approval prompt" not in flat(OMNI_GUIDANCE)


def test_guidance_keeps_approvals_in_the_chat_and_never_sends_the_person_to_a_command() -> None:
    guidance = flat(OMNI_GUIDANCE)
    assert (
        "A call that needs approval shows a card the person answers in place, here or under "
        "Waiting on you; wait for it, then carry on."
    ) in guidance
    assert "Lookups and edits on your own board and agents run here, not handed off." in guidance
    assert (
        "Never tell a person to run a command, paste a `!` line or do a step by hand." in guidance
    )


def test_the_hand_off_skill_says_where_a_long_jobs_approval_will_appear() -> None:
    skill = skill_text("omni-hand-off")
    assert (
        "A big or long job goes to a task, and say in one line where its approval will appear: "
        "under Waiting on you."
    ) in skill
    assert "A small write or command that needs approval stays in the chat" in skill


def test_a_scheduled_run_in_a_persons_chat_is_refused_because_no_one_can_answer_its_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(unprompted, "agent_project_id", lambda factory, conversation: "project")
    monkeypatch.setattr(unprompted, "is_team_session", lambda factory, conversation: False)
    run = SimpleNamespace(
        id="run-session", root_conversation_id=None, labels={SCHEDULED_TASK_RUN_LABEL_KEY: "run"}
    )
    chat = SimpleNamespace(id="chat-session", root_conversation_id=None, labels={})
    allowed = next(iter(unprompted.FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS))

    assert unprompted.front_lead_prompt_answer(object(), run, "Bash") == "deny"
    assert unprompted.front_lead_prompt_answer(object(), chat, "Bash") is None
    assert unprompted.front_lead_prompt_answer(object(), run, allowed) == "allow"
    assert "`!`" not in unprompted.UNATTENDED_RUN_REFUSAL
