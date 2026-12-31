"""Journeys: a role's ticket still gets worked when a server restart loses its first turn.

A ticket is filed to one of the board's roles, as the back office files a sub-task, and the
server is started again the moment the ticket's worker is linked, before that worker's first
turn reaches it. By the server's own timestamps, a worker is at work on the ticket within 60 s
of the restart, or the ticket says it hasn't been picked up within 5 min. It never sits with an
idle session and nothing said.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from omnigent.factory.assignees import identity_assignee
from omnigent.factory.ticket_workers import _WORKING
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, _items

#: The bars: a worker at work within 60 s of the restart, else a notice within 5 min.
_WORKER_WITHIN_S = 60.0
_NOTICE_WITHIN_S = 300.0
_POLL_S = 5.0
#: How often the worker's link is looked for, so the restart lands before its first turn.
_LINK_POLL_S = 0.1
#: What the sub-task says when its role hasn't picked it up, or its idle worker is woken.
_NOTICES = ("hasn't picked it up", "given its turn again")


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


def _poll(check: Any, deadline: float, message: str) -> Any:
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    raise AssertionError(message)


def _events(agent: AgentStack, ticket_id: str) -> list[dict[str, Any]]:
    return _listed(agent, f"/v1/projects/{agent.project_id}/tickets/{ticket_id}/events")


def _role(agent: AgentStack) -> str:
    """A role made up front, so the ticket's worker is the only session started: its id."""
    response = agent.client(OWNER).post(
        f"/v1/projects/{agent.project_id}/identities",
        json={"name": "Greeting writer", "instructions": "Write the code a ticket asks for."},
    )
    assert response.status_code in (200, 201), response.text
    return str(response.json()["id"])


def _worker_linked(agent: AgentStack, ticket_id: str) -> bool:
    return any(
        link.get("involvement") == _WORKING for link in agent.task_session_links(OWNER, ticket_id)
    )


def _working_at(agent: AgentStack, ticket_id: str) -> float | None:
    """When a session linked to the ticket first made a tool call or wrote a reply."""
    times = [
        float(item["created_at"])
        for link in agent.task_session_links(OWNER, ticket_id)
        for item in _items(agent.client(OWNER), str(link["session_id"]))
        if item.get("created_at") is not None
        and (
            item.get("type") == "function_call"
            or (
                item.get("type") == "message"
                and (item.get("data") if isinstance(item.get("data"), dict) else item).get("role")
                == "assistant"
            )
        )
    ]
    return min(times) if times else None


def _noticed_at(agent: AgentStack, ticket_id: str) -> float | None:
    return next(
        (
            float(event["created_at"])
            for event in _events(agent, ticket_id)
            if any(
                notice in str((event.get("payload") or {}).get("text", "")) for notice in _NOTICES
            )
        ),
        None,
    )


@pytest.mark.timeout(int(TASK_TIMEOUT_S) + 900)
def test_a_sub_task_filed_before_a_back_office_restart_is_worked_or_flagged(
    agent: AgentStack,
) -> None:
    agent.start_host(OWNER)
    role_id = _role(agent)
    ticket_id = agent.file_ticket(
        OWNER,
        "Add a greeting helper",
        "Write a function greet(name) in src/greet.py that returns 'Hello, <name>.', then post "
        "what you wrote as your result on this ticket.",
        assignee=identity_assignee(role_id),
    )
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while not _worker_linked(agent, ticket_id):
        assert time.monotonic() < deadline, (
            f"no worker was started on {ticket_id}\n{agent.stack.log_tail()}"
        )
        time.sleep(_LINK_POLL_S)
    # Lose the worker's first turn, as an app deploy does, before it reaches the worker.
    restarted_at = time.time()
    agent.stack.restart_server()
    began = _working_at(agent, ticket_id)
    if began is not None and began < restarted_at:
        pytest.skip(f"the worker began {ticket_id} before the restart")

    # Read until a worker is at work within its bar, or a notice is up, or both bars pass.
    def outcome() -> tuple[float | None, float | None] | None:
        working, noticed = _working_at(agent, ticket_id), _noticed_at(agent, ticket_id)
        if noticed is not None or (
            working is not None and working - restarted_at <= _WORKER_WITHIN_S
        ):
            return working, noticed
        return None

    try:
        working, noticed = _poll(
            outcome, min(deadline, time.monotonic() + _NOTICE_WITHIN_S + 60), "no outcome"
        )
    except AssertionError:
        working, noticed = _working_at(agent, ticket_id), _noticed_at(agent, ticket_id)
    if noticed is None and working is not None and working - restarted_at <= _WORKER_WITHIN_S:
        # Every recovery of a lost turn says so on the ticket, so this first turn survived.
        pytest.skip(f"the worker's first turn on {ticket_id} survived the restart")
    on_time = (working is not None and working - restarted_at <= _WORKER_WITHIN_S) or (
        noticed is not None and noticed - restarted_at <= _NOTICE_WITHIN_S
    )
    assert on_time, (
        f"after the restart, a worker at work after "
        f"{None if working is None else round(working - restarted_at)}s and a notice after "
        f"{None if noticed is None else round(noticed - restarted_at)}s: "
        f"{agent.task_session_links(OWNER, ticket_id)}\n{agent.stack.log_tail()}"
    )
