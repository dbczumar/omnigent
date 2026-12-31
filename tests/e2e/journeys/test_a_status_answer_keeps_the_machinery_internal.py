"""Journeys: asked how a task is going, the agent answers as itself, not as its machinery.

A fresh agent whose job is fixing its owner's KPI dashboard takes a task in the chat. Its
back office routes the task, setting up whoever does the work and filing it under the task,
and leaves a note for agents saying so. The owner then asks the same chat "How's this task
going?". The reply speaks of the work as the agent's own: it never mentions a helper, a
role, the back office or a board number, none of which the person can see.

It runs the real server, host and Claude Code on a real model, and asserts only words that
name the machinery, never the reply's wording otherwise.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import (
    TASK_TIMEOUT_S,
    AgentStack,
    ModelGateway,
    agent_stack,
)

_INSTRUCTIONS = (
    "You keep your owner's sales KPI dashboard correct: you find and fix wrong numbers on it."
)
_REQUEST = (
    "The weekly revenue tile on my KPI dashboard shows last month's number. Please track "
    "this as a task and get it fixed; check with me before any change that's hard to undo."
)
_STATUS_QUESTION = "How's this task going?"
_POLL_S = 5.0
_APPROVAL_ROUNDS = 3
#: Words that name what the person can't see. A board number is a ticket reference.
_MACHINERY = (
    re.compile(r"\bhelpers?\b", re.IGNORECASE),
    re.compile(r"\broles?\b", re.IGNORECASE),
    re.compile(r"\bback[- ]office\b", re.IGNORECASE),
    re.compile(r"\bT-\d+\b"),
)


@pytest.fixture
def kpi_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="KPI Keeper",
        instructions=_INSTRUCTIONS,
    ) as stack:
        yield stack


def _tickets(agent: AgentStack) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(
            f"/v1/projects/{agent.project_id}/tickets", params={"after": after} if after else {}
        )
        assert response.status_code == 200, response.text
        body = response.json()
        rows.extend(body.get("data", []))
        after = body.get("next_cursor")
        if not after:
            return rows


def _agent_note(agent: AgentStack, ticket_id: str) -> bool:
    """Whether the task has a note for agents, as the back office leaves once it routes."""
    response = agent.client(OWNER).get(
        f"/v1/projects/{agent.project_id}/tickets/{ticket_id}/events"
    )
    assert response.status_code == 200, response.text
    return any(
        event.get("kind") == "comment"
        and event.get("session_id")
        and (event.get("payload") or {}).get("audience") == "agents"
        for event in response.json().get("data", [])
    )


def _routed_task(agent: AgentStack) -> dict[str, Any] | None:
    """The person's task, once the board holds its work and the routing note is on it."""
    tickets = _tickets(agent)
    if len(tickets) < 2:
        return None
    task = min(tickets, key=lambda ticket: ticket["created_at"])
    return task if _agent_note(agent, str(task["id"])) else None


@pytest.mark.timeout(int(TASK_TIMEOUT_S) + 900)
def test_a_status_answer_after_routing_names_no_helper_role_or_board_number(
    kpi_agent: AgentStack,
) -> None:
    agent = kpi_agent
    chat = agent.chat(OWNER)
    turn = agent.send(OWNER, chat, _REQUEST)
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, chat, turn)
    assert turn.status != "failed", turn.text

    deadline = time.monotonic() + TASK_TIMEOUT_S
    while (task := _routed_task(agent)) is None:
        if time.monotonic() > deadline:
            raise AssertionError(f"the task was never routed\n{agent.stack.log_tail()}")
        time.sleep(_POLL_S)
    print(f"routed task {task['id']}: {task['title']!r}")

    answer = agent.send(OWNER, chat, _STATUS_QUESTION)
    assert answer.status != "failed", answer.text
    print(f"status answer:\n{answer.text}")
    named = [found.group(0) for pattern in _MACHINERY if (found := pattern.search(answer.text))]
    assert not named, f"the status answer names the machinery {named}:\n{answer.text}"
