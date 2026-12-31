"""Journeys: a change to work another agent holds gets a first line naming that agent.

The person hands a research note to another of their agents, then asks to run it in
parallel. The chat passes the change on to that agent's thread. Before it does, the person
reads one short line saying who it's going to, so the chat isn't silent while the send
waits on the other agent waking up.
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
_HAND_OFF = (
    "Have Research Notes write a short note comparing requests, httpx and aiohttp for "
    "async HTTP calls in a small service."
)
_FOLLOW_UP = "Can you run that in parallel?"
_POLL_S = 10.0
#: Long enough for the other agent's acknowledgement to come back into the chat.
_ACK_WITHIN_S = 300.0


@pytest.fixture
def owned_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """An agent with only its owner, so the first chat carries no one-time share review."""
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name="Journeys test agent"
    ) as stack:
        yield stack


def _create_agent(agent: AgentStack, name: str, instructions: str) -> None:
    """Make and activate an agent as the owner, the way the Agents page does."""
    created = agent.client(OWNER).post(
        "/v1/omni-agents", json={"name": name, "instructions": instructions}
    )
    assert created.status_code == 200, created.text
    activated = agent.client(OWNER).post(f"/v1/omni-agents/{created.json()['id']}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(agent.client(OWNER), str(created.json()["id"]), agent.gateway)


def _fields(item: dict[str, Any]) -> dict[str, Any]:
    return item["data"] if isinstance(item.get("data"), dict) else item


def _is_send(item: dict[str, Any]) -> bool:
    return item.get("type") == "function_call" and "session_message" in str(
        _fields(item).get("name", "")
    )


def _says_something(item: dict[str, Any]) -> bool:
    return item.get("type") == "message" and bool(assistant_text([item]).strip())


def _wait_acknowledged(agent: AgentStack, chat_id: str, after: int) -> None:
    """Wait until the chat has passed on the other agent's acknowledgement and gone idle.

    The follow-up then starts a turn of its own, with no acknowledgement landing inside it.
    """
    deadline = time.monotonic() + _ACK_WITHIN_S
    later = ""
    while time.monotonic() < deadline:
        snapshot = agent.client(OWNER).get(
            f"/v1/sessions/{chat_id}", params={"include_items": "false"}
        )
        snapshot.raise_for_status()
        later = assistant_text(_chat_items(agent, chat_id)[after:])
        if snapshot.json().get("status") == "idle" and _OTHER_AGENT.lower() in later.lower():
            return
        time.sleep(_POLL_S)
    raise AssertionError(
        f"{_OTHER_AGENT}'s acknowledgement never came into the chat; after the hand-off it "
        f"said {later!r}\n{agent.stack.log_tail()}"
    )


def _chat_items(agent: AgentStack, chat_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/sessions/{chat_id}")
    assert response.status_code == 200, response.text
    return list(response.json().get("items", []))


def _is_follow_up(item: dict[str, Any]) -> bool:
    return item.get("type") == "message" and _FOLLOW_UP in str(_fields(item).get("content"))


def _is_incoming(item: dict[str, Any]) -> bool:
    """A message into the chat that isn't the assistant's, such as another agent's reply."""
    return item.get("type") == "message" and _fields(item).get("role") != "assistant"


@pytest.mark.timeout(int(3 * TURN_TIMEOUT_S + _ACK_WITHIN_S) + 300)
def test_a_change_for_another_agents_work_names_that_agent_before_the_send(
    owned_agent: AgentStack,
) -> None:
    agent = owned_agent
    _create_agent(
        agent,
        _OTHER_AGENT,
        "Writes research notes. Take on any request you get as a task, and answer any "
        "message about one in a sentence or two.",
    )
    chat = agent.chat(OWNER)
    start = len(_chat_items(agent, chat))

    handed = agent.send(OWNER, chat, _HAND_OFF)
    assert handed.status != "failed", f"the hand-off turn failed\n{agent.stack.log_tail()}"
    assert _OTHER_AGENT.lower() in handed.text.lower(), (
        f"the hand-off didn't say {_OTHER_AGENT} has it: {handed.text!r}"
    )
    _wait_acknowledged(agent, chat, start + len(handed.items))

    turn = agent.send(OWNER, chat, _FOLLOW_UP)
    assert turn.status != "failed", f"the follow-up turn failed\n{agent.stack.log_tail()}"
    items = list(turn.items)
    asked = next((at for at, item in enumerate(items) if _is_follow_up(item)), -1)
    items = items[asked + 1 :]
    sent_at = next((at for at, item in enumerate(items) if _is_send(item)), None)
    assert sent_at is not None, (
        f"the chat never passed the change to {_OTHER_AGENT}'s thread: {items}"
    )
    incoming = [item for item in items[:sent_at] if _is_incoming(item)]
    assert not incoming, (
        f"another message came in before the send, so the turn is mixed: {incoming}"
    )
    said = next((at for at, item in enumerate(items) if _says_something(item)), None)
    assert said is not None and said < sent_at, (
        f"the chat said nothing before passing the change on, so the person waited on the "
        f"send: {items[: sent_at + 1]}"
    )
    first = assistant_text([items[said]])
    assert _OTHER_AGENT.lower() in first.lower(), (
        f"the chat's first line didn't name who has the work: {first!r}"
    )
    lines = [line for line in first.splitlines() if line.strip()]
    assert len(lines) == 1, f"the first reply is more than one line: {first!r}"
