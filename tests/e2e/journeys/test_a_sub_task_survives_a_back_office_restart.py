"""Journeys: a sub-task filed just before its back office restarts still gets worked.

The back office splits a person's task into a sub-task for one of the board's roles, and is
then started again before that sub-task's worker begins. By the server's own timestamps, a
worker is at work on the sub-task within 60 s of the restart, or the sub-task says it hasn't
been picked up within 5 min. It never sits with an idle session and nothing said.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, _items

#: The bars: a worker at work within 60 s of the restart, else a notice within 5 min.
_WORKER_WITHIN_S = 60.0
_NOTICE_WITHIN_S = 300.0
_POLL_S = 5.0
_REVIVED = "The back office wasn't running, so it was started again."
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


def _sub_task(agent: AgentStack, task_id: str) -> dict[str, Any] | None:
    return next(
        (
            ticket
            for ticket in _listed(agent, f"/v1/projects/{agent.project_id}/tickets")
            if ticket.get("parent_id") == task_id
        ),
        None,
    )


def _revived_at(agent: AgentStack, task_id: str) -> float | None:
    return next(
        (
            float(event["created_at"])
            for event in _events(agent, task_id)
            if (event.get("payload") or {}).get("text") == _REVIVED
        ),
        None,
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
                and (item.get("data") or {}).get("role") == "assistant"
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
    task_id = agent.file_task(
        OWNER,
        "Add a greeting helper",
        "Split this into one sub-task for an engineer role on your board and let that role do "
        "it: write a function greet(name) in src/greet.py that returns 'Hello, <name>.'. "
        "Don't write the code yourself.",
    )
    deadline = time.monotonic() + TASK_TIMEOUT_S
    sub_task = _poll(
        lambda: _sub_task(agent, task_id),
        deadline,
        f"the back office filed no sub-task\n{agent.stack.log_tail()}",
    )
    # The back office's restart, as the server recorded it; within minutes of the filing.
    restarted_at = _poll(
        lambda: _revived_at(agent, task_id),
        min(deadline, time.monotonic() + _NOTICE_WITHIN_S),
        f"the back office was never started again on {task_id}; this case needs that\n"
        f"{agent.stack.log_tail()}",
    )

    # Read until a worker is at work within its bar, or a notice is up, or both bars pass.
    def outcome() -> tuple[float | None, float | None] | None:
        working, noticed = _working_at(agent, sub_task["id"]), _noticed_at(agent, sub_task["id"])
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
        working, noticed = _working_at(agent, sub_task["id"]), _noticed_at(agent, sub_task["id"])
    on_time = (working is not None and working - restarted_at <= _WORKER_WITHIN_S) or (
        noticed is not None and noticed - restarted_at <= _NOTICE_WITHIN_S
    )
    assert on_time, (
        f"after the restart, a worker at work after "
        f"{None if working is None else round(working - restarted_at)}s and a notice after "
        f"{None if noticed is None else round(noticed - restarted_at)}s: "
        f"{agent.task_session_links(OWNER, sub_task['id'])}\n{agent.stack.log_tail()}",
        sub_task,
    )
