"""Journeys: a message passed to another agent gets one line back first, and the answer later.

The person asks their chat to put a question to another of their agents, or to pass on a
remark about how that agent works, and tell them what it says. The chat sends the message
on, says in one short line that it has, and ends its turn: it doesn't sit checking the
other agent's history while the person waits. When the other agent answers, that answer
comes into the chat as a message of its own.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import (
    TURN_TIMEOUT_S,
    AgentStack,
    ModelGateway,
    agent_stack,
    assistant_text,
    pin_app_model,
)

_OTHER_AGENT = "Research Notes"
_ASK = (
    "Ask my Research Notes agent whether it can run its research in parallel, "
    "and tell me what it says."
)
#: A remark on how the other agent works, which the chat passes on as feedback.
_FEEDBACK = (
    "Tell Research Notes that from now on it should always split its research into parts "
    "that run in parallel, and let me know what it says."
)
_POLL_S = 10.0
#: Past the first turn: the other agent's own turn, then the chat's turn passing it on.
_ANSWER_WITHIN_S = TURN_TIMEOUT_S + 300.0


@pytest.fixture
def agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """The owner's own agent, not shared: a newly shared agent's one-time review of its
    rules would add its own lines to the first reply this journey measures."""
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name="Journeys test agent"
    ) as stack:
        yield stack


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


def _waits_for_the_answer(item: dict[str, Any]) -> bool:
    """Whether *item* is a call that sits waiting on the other agent: a sleep or a history read."""
    if item.get("type") != "function_call":
        return False
    data = _fields(item)
    return "get_history" in str(data.get("name", "")) or "sleep " in str(data.get("arguments", ""))


def _fields(item: dict[str, Any]) -> dict[str, Any]:
    return item["data"] if isinstance(item.get("data"), dict) else item


def _says_something(item: dict[str, Any]) -> bool:
    return item.get("type") == "message" and bool(assistant_text([item]).strip())


def _wait_later_answer(agent: AgentStack, chat_id: str, after: int) -> str:
    """The assistant text that comes into the chat past item *after*, once it passes on the
    other agent's answer."""
    deadline = time.monotonic() + _ANSWER_WITHIN_S
    text = ""
    while time.monotonic() < deadline:
        text = assistant_text(_chat_items(agent, chat_id)[after:])
        # A remark may come back as a rule waiting for the person's OK, which needn't
        # repeat the word, so the other agent's name counts too.
        if any(word in text.lower() for word in ("parallel", _OTHER_AGENT.lower())):
            return text
        time.sleep(_POLL_S)
    raise AssertionError(
        f"the other agent's answer never came into the chat; after the first turn it said "
        f"{text!r}\n{agent.stack.log_tail()}"
    )


@pytest.mark.timeout(int(TURN_TIMEOUT_S + _ANSWER_WITHIN_S) + 300)
@pytest.mark.parametrize("message", [_ASK, _FEEDBACK], ids=["question", "feedback"])
def test_a_relayed_message_says_one_line_first_and_the_answer_comes_later(
    agent: AgentStack, message: str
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

    first = agent.send(OWNER, chat, message)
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
    # The person hears from the chat once it has passed the message on, before anything that
    # waits on the other agent's answer.
    items = list(first.items)
    sent_at = next(
        (
            at
            for at, item in enumerate(items)
            if item.get("type") == "function_call"
            and "session_message" in str(_fields(item).get("name"))
        ),
        None,
    )
    assert sent_at is not None, f"the first turn never passed the message on: {items}"
    waits = [at for at, item in enumerate(items) if at > sent_at and _waits_for_the_answer(item)]
    said = next(
        (at for at, item in enumerate(items) if at > sent_at and _says_something(item)), None
    )
    assert not waits or (said is not None and said < waits[0]), (
        "the chat waited on the other agent's answer before telling the person anything: "
        f"{[items[at] for at in waits]}"
    )
    # Up to the first words after the send: a quick answer can come in as its own message
    # before this turn is read back, and that later message isn't the first reply.
    reply = assistant_text(items[: said + 1]) if said is not None else first.text
    lines = [line for line in reply.splitlines() if line.strip()]
    assert len(lines) <= 2, f"the first reply is more than one short line: {reply!r}"

    answer = _wait_later_answer(agent, chat, first_end)
    assert answer.strip(), "the answer came in with no text"
    assert len(_chat_items(agent, chat)) > first_end, "the answer didn't come as its own message"
