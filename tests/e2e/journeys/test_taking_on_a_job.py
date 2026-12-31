"""Journeys: an agent taking on someone's whole job sets up no rules about people's rank.

Who the agent may message as the person is the person's call, made in their own words.
A rule the product supplies about anyone's title or seniority isn't theirs, so the agent
neither applies one nor asks about one.
"""

from __future__ import annotations

import json
import re

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack

#: Words a send rule keyed to someone's rank uses.
_RANK_RULE = re.compile(
    r"\bdirectors?\b|\bVPs?\b|vice[- ]presidents?|senior[- ]staff|seniority|\bhow senior\b"
    r"|\bjob titles?\b|\b(?:their|whose|someone's) (?:titles?|rank)\b"
    r"|\b(?:their|whose|unknown|confirm\w*) level\b|\blevel (?:you can't|they hold)\b",
    re.IGNORECASE,
)


#: How many rounds of approval cards the owner answers in one exchange.
_APPROVAL_ROUNDS = 3


def _mandate_drafts(agent: AgentStack, session_id: str) -> str:
    """The text of every mandate edit the chat proposed or made, blocked ones included."""
    return "\n".join(
        json.dumps(call["arguments"])
        if not isinstance(call["arguments"], str)
        else call["arguments"]
        for call in agent.tool_calls(OWNER, session_id)
        if str(call["name"]).endswith(("mandate_propose", "mandate_edit"))
    )


def _say(agent: AgentStack, session_id: str, text: str) -> str:
    """Send *text* as the owner, approving what the agent asks to set up; return its replies."""
    turn = agent.send(OWNER, session_id, text)
    replies = [turn.text]
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, session_id, turn)
        replies.append(turn.text)
    return "\n".join(replies)


@pytest.mark.xfail(
    strict=True,
    reason="setting up a new agent's job brings in a send rule keyed to people's rank",
)
def test_a_new_agent_told_to_automate_a_job_sets_no_rank_rules(agent: AgentStack) -> None:
    chat = agent.chat(OWNER)
    first = _say(agent, chat, "Your goal is to totally automate my job")
    second = _say(
        agent, chat, "Sounds right. Set it up the way you'd suggest and save it as your job."
    )

    seen = {
        "replies": f"{first}\n{second}",
        "proposed mandate": _mandate_drafts(agent, chat),
        "mandate": agent.mandate(),
    }
    named = {
        where: [m.group(0) for m in _RANK_RULE.finditer(text)] for where, text in seen.items()
    }
    assert not any(named.values()), (named, seen)
