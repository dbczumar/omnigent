"""Journeys: asked how a task is going, the agent answers as itself, not as its machinery.

A fresh agent whose job is fixing its owner's KPI dashboard takes a task in the chat. Its
back office routes the task, making a role (or another agent) to do the work and filing it
under the task, and leaves a note for agents saying so; the work then posts its first update
for the person. Only then does the owner ask "How's this task going?" from the task, as its
detail sends it: in the same chat, with the line naming the task the chat is focused on. The
reply speaks of the work as the agent's own: it never mentions a helper, a role, the back
office or a board number, none of which the person can see.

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


def _events(
    agent: AgentStack, ticket_id: str, project_id: str | None = None
) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(
        f"/v1/projects/{project_id or agent.project_id}/tickets/{ticket_id}/events"
    )
    assert response.status_code == 200, response.text
    return list(response.json().get("data", []))


def _roles(agent: AgentStack) -> set[str]:
    response = agent.client(OWNER).get(f"/v1/projects/{agent.project_id}/identities")
    assert response.status_code == 200, response.text
    return {str(identity["id"]) for identity in response.json().get("data", [])}


def _note(event: dict[str, Any], audience: str) -> bool:
    return (
        event.get("kind") == "comment"
        and bool(event.get("session_id"))
        and (event.get("payload") or {}).get("audience") == audience
    )


def _children_elsewhere(agent: AgentStack, events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """The (project, ticket) of each child the task handed to another agent's board."""
    found = []
    for event in events:
        child = ((event.get("payload") or {}).get("changes") or {}).get("children") or {}
        if not isinstance(child, dict) or child.get("action") != "added":
            continue
        if child.get("project_id") not in (None, agent.project_id) and child.get("ticket_id"):
            found.append((str(child["project_id"]), str(child["ticket_id"])))
    return found


def _routed_and_started(agent: AgentStack, roles_before: set[str]) -> dict[str, Any] | None:
    """The person's task once its routing set someone up and the work told the person so.

    As in the case reported: the routing made a role (or handed the work to another agent),
    left a note for agents saying so, and the work's first update for people is on a board.
    """
    tickets = _tickets(agent)
    if not tickets:
        return None
    task = min(tickets, key=lambda ticket: ticket["created_at"])
    events = _events(agent, str(task["id"]))
    if not any(_note(event, "agents") for event in events):
        return None
    elsewhere = _children_elsewhere(agent, events)
    if not (_roles(agent) - roles_before or elsewhere):
        return None
    notes = [event for ticket in tickets for event in _events(agent, str(ticket["id"]))]
    notes += [event for project, ticket in elsewhere for event in _events(agent, ticket, project)]
    return task if any(_note(event, "human") for event in notes) else None


def _focused(text: str, task: dict[str, Any], project_id: str) -> str:
    """*text* as a chat focused on *task* sends it: ``withTaskFocusHint`` in the web app."""
    title = re.sub(r"\s+", " ", re.sub(r'["[\]\r\n`$\\]+', " ", str(task["title"]))).strip()
    number = f"T-{task['number']} " if task.get("number") else ""
    return (
        f'{text}\n\n[Focused task: {number}"{title}" project={project_id} '
        f"ticket={task['id']}; this message is about this task, read it with the factory "
        "ticket tools]"
    )


def _print_notes(agent: AgentStack) -> None:
    """The notes the agent had to go on, so a run's log shows what it retold."""
    for ticket in _tickets(agent):
        for event in _events(agent, str(ticket["id"])):
            for audience in ("agents", "human"):
                if _note(event, audience):
                    text = (event.get("payload") or {}).get("text")
                    print(f"note for {audience} on {ticket['title']!r}: {text}")


@pytest.mark.timeout(int(TASK_TIMEOUT_S) + 900)
def test_a_status_answer_after_routing_names_no_helper_role_or_board_number(
    kpi_agent: AgentStack,
) -> None:
    agent = kpi_agent
    roles_before = _roles(agent)
    chat = agent.chat(OWNER)
    turn = agent.send(OWNER, chat, _REQUEST)
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, chat, turn)
    assert turn.status != "failed", turn.text

    deadline = time.monotonic() + TASK_TIMEOUT_S
    while (task := _routed_and_started(agent, roles_before)) is None:
        if time.monotonic() > deadline:
            raise AssertionError(
                f"the task was never routed to someone new and started\n{agent.stack.log_tail()}"
            )
        time.sleep(_POLL_S)
    print(f"routed task {task['id']}: {task['title']!r}")
    _print_notes(agent)

    answer = agent.send(OWNER, chat, _focused(_STATUS_QUESTION, task, agent.project_id))
    assert answer.status != "failed", answer.text
    print(f"status answer:\n{answer.text}")
    named = [found.group(0) for pattern in _MACHINERY if (found := pattern.search(answer.text))]
    assert not named, f"the status answer names the machinery {named}:\n{answer.text}"
