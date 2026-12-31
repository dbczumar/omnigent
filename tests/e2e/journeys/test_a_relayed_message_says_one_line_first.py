"""Journeys: a message passed to another agent gets one line back first, and the answer later.

The person asks their chat to put a question to another of their agents and tell them what
it says. The chat sends the question on, says in one short line that it has, and ends its
turn: it doesn't sit checking the other agent's history while the person waits. When the
other agent answers, that answer comes into the chat as a message of its own.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TURN_TIMEOUT_S, AgentStack, assistant_text, pin_app_model

_OTHER_AGENT = "Research Notes"
_ASK = (
    "Ask my Research Notes agent whether it can run its research in parallel, "
    "and tell me what it says."
)
_POLL_S = 10.0
#: Past the first turn: the other agent's own turn, then the chat's turn passing it on.
_ANSWER_WITHIN_S = TURN_TIMEOUT_S + 300.0


def _create_agent(agent: AgentStack, name: str, instructions: str) -> dict[str, Any]:
    """Make and activate an agent as the owner, the way the Agents page does."""
    created = agent.client(OWNER).post(
        "/v1/omni-agents", json={"name": name, "instructions": instructions}
    )
    assert created.status_code == 200, created.text
    activated = agent.client(OWNER).post(f"/v1/omni-agents/{created.json()['id']}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(agent.client(OWNER), str(created.json()["id"]), agent.gateway)
    return dict(created.json())


def _chat_items(agent: AgentStack, chat_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/sessions/{chat_id}")
    assert response.status_code == 200, response.text
    return list(response.json().get("items", []))


def _wait_later_answer(agent: AgentStack, chat_id: str, after: int) -> str:
    """The assistant text that comes into the chat past item *after*, once it mentions the
    other agent's answer."""
    deadline = time.monotonic() + _ANSWER_WITHIN_S
    text = ""
    while time.monotonic() < deadline:
        text = assistant_text(_chat_items(agent, chat_id)[after:])
        if "parallel" in text.lower():
            return text
        time.sleep(_POLL_S)
    raise AssertionError(
        f"the other agent's answer never came into the chat; after the first turn it said "
        f"{text!r}\n{agent.stack.log_tail()}"
    )


@pytest.mark.timeout(int(TURN_TIMEOUT_S + _ANSWER_WITHIN_S) + 300)
def test_a_relayed_message_says_one_line_first_and_the_answer_comes_later(
    agent: AgentStack,
) -> None:
    _create_agent(
        agent,
        _OTHER_AGENT,
        "Keeps research notes. Answer any message you get in a few sentences after a short "
        "look, for example with a note on how you would split a piece of research into "
        "parts that run in parallel.",
    )
    chat = agent.chat(OWNER)
    before = len(_chat_items(agent, chat))

    first = agent.send(OWNER, chat, _ASK)
    assert first.status != "failed", f"the first turn failed\n{agent.stack.log_tail()}"
    first_end = before + len(first.items)
    calls = [str(call["name"]) for call in agent.tool_calls(OWNER, chat)]

    assert _OTHER_AGENT.lower() in first.text.lower(), (
        f"the first reply didn't say who it passed the message to: {first.text!r}"
    )
    assert any("session_message" in name for name in calls), (
        f"the chat never passed the message on; it called {calls}"
    )
    assert not any("get_history" in name for name in calls), (
        f"the chat checked the other agent's history before replying; it called {calls}"
    )
    lines = [line for line in first.text.splitlines() if line.strip()]
    assert len(lines) <= 2, f"the first reply is more than one short line: {first.text!r}"

    answer = _wait_later_answer(agent, chat, first_end)
    assert answer.strip(), "the answer came in with no text"
    assert len(_chat_items(agent, chat)) > first_end, "the answer didn't come as its own message"
