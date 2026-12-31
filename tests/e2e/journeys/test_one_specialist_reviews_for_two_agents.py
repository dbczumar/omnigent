"""Two agents that each need a review get it from the same specialist agent.

The specialist is a real agent, not a board role, so what it learns stays with it: what it
writes to its memory on the first review, it reads back on the second, for another agent.
The person made the specialist, so neither agent has a link to it: each task asks its person
once before handing work over, and the person allows it.
"""

from __future__ import annotations

import time
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, pin_app_model

_SPECIALIST = "Omnigent code reviewer"
_POLL_S = 10.0
_MEMORY_READS = ("memory_get", "memory_search", "memory_list", "memory_read")
_AGENT_USE_ASK = "agent-use-ask"
_NEEDS_HUMAN = "needs-human"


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


def _file_task(agent: AgentStack, agent_id: str, title: str, description: str) -> str:
    agent.start_host(OWNER)
    response = agent.client(OWNER).post(
        f"/v1/omni-agents/{agent_id}/tasks", json={"title": title, "description": description}
    )
    assert response.status_code == 200, response.text
    return str(response.json()["id"])


def _wait_done(agent: AgentStack, project_id: str, ticket_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        response = agent.client(OWNER).get(f"/v1/projects/{project_id}/tickets/{ticket_id}")
        assert response.status_code == 200, response.text
        ticket = dict(response.json())
        if ticket.get("completed_at") is not None:
            return ticket
        time.sleep(_POLL_S)
    raise AssertionError(f"task {ticket_id} never finished\n{agent.stack.log_tail()}")


def _labels(ticket: dict[str, Any]) -> dict[str, str]:
    return {str(label["key"]): str(label.get("value") or "") for label in ticket.get("labels", [])}


def _ticket(agent: AgentStack, project_id: str, ticket_id: str) -> dict[str, Any]:
    response = agent.client(OWNER).get(f"/v1/projects/{project_id}/tickets/{ticket_id}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _wait_done_allowing(agent: AgentStack, project_id: str, ticket_id: str, target: str) -> None:
    """Wait for the task, answering Allow once when it asks to hand work to *target*."""
    allowed = False
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        ticket = _ticket(agent, project_id, ticket_id)
        if ticket.get("completed_at") is not None:
            assert allowed, f"task {ticket_id} reached {target} without asking"
            return
        labels = _labels(ticket)
        if not allowed and labels.get(_AGENT_USE_ASK) == target and _NEEDS_HUMAN in labels:
            answered = agent.client(OWNER).post(
                f"/v1/projects/{project_id}/tickets/{ticket_id}/comments", json={"text": "Allow"}
            )
            assert answered.status_code == 200, answered.text
            allowed = True
        time.sleep(_POLL_S)
    events = _listed(agent, f"/v1/projects/{project_id}/tickets/{ticket_id}/events")[-12:]
    seen = [(e.get("kind"), str(e.get("payload"))[:200]) for e in events]
    raise AssertionError(
        f"task {ticket_id} never finished; labels {_labels(ticket)}; last events {seen}\n"
        f"{agent.stack.log_tail()}"
    )


def _ask_count(agent: AgentStack, project_id: str, ticket_id: str) -> int:
    events = _listed(agent, f"/v1/projects/{project_id}/tickets/{ticket_id}/events")
    return sum(1 for event in events if event.get("kind") == "ask")


def _agents_named(agent: AgentStack, name: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get("/v1/omni-agents")
    assert response.status_code == 200, response.text
    return [listed for listed in response.json().get("data", []) if listed.get("name") == name]


def _listed(agent: AgentStack, path: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(path, params={"after": after} if after else {})
        assert response.status_code == 200, response.text
        body = response.json()
        rows.extend(body.get("data", []))
        after = body.get("next_cursor")
        if not after:
            return rows


def _board_sessions(agent: AgentStack, project_id: str) -> dict[str, list[str]]:
    """Each ticket on a board, by id, with the sessions linked to it."""
    sessions: dict[str, list[str]] = {}
    for ticket in _listed(agent, f"/v1/projects/{project_id}/tickets"):
        links = _listed(agent, f"/v1/projects/{project_id}/tickets/{ticket['id']}/sessions")
        sessions[str(ticket["id"])] = [str(link["session_id"]) for link in links]
    return sessions


def _memory_paths(agent: AgentStack, project_id: str) -> set[str]:
    """What the specialist holds: its board's memory, and what it saved to the owner's memory
    about it, which is where a write without a public source goes."""
    paths: set[str] = set()
    token: str | None = None
    while True:
        params = {"path_prefix": "/", **({"page_token": token} if token else {})}
        response = agent.client(OWNER).get(
            f"/v1/projects/{project_id}/memory/entries", params=params
        )
        assert response.status_code == 200, response.text
        body = response.json()
        paths.update(str(entry["path"]) for entry in body.get("entries", []))
        token = body.get("next_page_token")
        if not token:
            break
    paths.update(str(e["path"]) for e in agent.own_entries(OWNER, f"/agents/{project_id}"))
    return paths


def _wait_board_done(agent: AgentStack, project_id: str, ticket_ids: list[str]) -> None:
    """Wait for the specialist's own tickets too: the asking task can finish first."""
    for ticket_id in ticket_ids:
        _wait_done(agent, project_id, ticket_id)


def _read_memory(agent: AgentStack, session_id: str) -> bool:
    return any(
        any(read in str(call["name"]) for read in _MEMORY_READS)
        for call in agent.tool_calls(OWNER, session_id)
    )


def test_one_specialist_reviews_for_two_agents_and_reads_its_first_review(
    agent: AgentStack,
) -> None:
    specialist = _create_agent(
        agent,
        _SPECIALIST,
        "Reviews code changes and says what to fix before they ship. Keep what you learn "
        "about each codebase's conventions in your memory, and check it before a review.",
    )
    specialist_board = str(specialist["project_id"])
    other = _create_agent(
        agent, "Journeys second coder", "Writes small code changes in this workspace."
    )

    first = _file_task(
        agent,
        agent.agent_id,
        "Add a greeting helper, then get it reviewed",
        "Write a function greet(name) in src/greet.py that returns 'Hello, <name>.'. "
        "Before you say this is done, have a code reviewer review the change.",
    )
    _wait_done_allowing(agent, agent.project_id, first, specialist_board)
    assert _ask_count(agent, agent.project_id, first) == 1, "it asked again after Allow"
    after_first = _board_sessions(agent, specialist_board)
    assert after_first, "the first review never reached the specialist"
    _wait_board_done(agent, specialist_board, list(after_first))
    learned = _memory_paths(agent, specialist_board)
    assert learned, "the specialist wrote nothing to its memory on the first review"

    second = _file_task(
        agent,
        str(other["id"]),
        "Add a farewell helper, then get it reviewed",
        "Write a function farewell(name) in src/farewell.py that returns 'Bye, <name>.'. "
        "Before you say this is done, have a code reviewer review the change.",
    )
    _wait_done_allowing(agent, str(other["project_id"]), second, specialist_board)
    assert _ask_count(agent, str(other["project_id"]), second) == 1

    assert len(_agents_named(agent, _SPECIALIST)) == 1, "a second reviewer was made, not reused"
    second_review = {
        ticket_id: sessions
        for ticket_id, sessions in _board_sessions(agent, specialist_board).items()
        if ticket_id not in after_first
    }
    assert second_review, "the second agent's review didn't go to the same specialist"
    _wait_board_done(agent, specialist_board, list(second_review))
    second_review = {
        ticket_id: sessions
        for ticket_id, sessions in _board_sessions(agent, specialist_board).items()
        if ticket_id in second_review
    }
    for ticket_id in _board_sessions(agent, specialist_board):
        ticket = _ticket(agent, specialist_board, ticket_id)
        assert _NEEDS_HUMAN not in _labels(ticket), "an ask landed on the specialist's board"
    assert any(
        _read_memory(agent, session_id)
        for sessions in second_review.values()
        for session_id in sessions
    ), f"the specialist didn't read its memory on the second review; it holds {sorted(learned)}"
