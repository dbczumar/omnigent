"""Journeys: a ticket filed to a role the board just made gets a worker within a minute.

A person's task needs a role the board doesn't have. The agent makes the role and files a
ticket to it. By the server's own timestamps, a worker is working that ticket within 60 s of
its filing. A role that's new to the board starts as fast as one it already had, and its
ticket never sits with no session and no notice.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from omnigent.factory.ticket_workers import WORKER_INVOLVEMENTS
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack

_ROLE = "Release notes writer"
#: Made up, so the role's ticket can only come from this task.
_VERSION = "9.9.9-harbor"
#: The bar: a worker within 60 s of a ticket's filing.
_WORKER_WITHIN_S = 60.0
_POLL_S = 5.0


def _listed(agent: AgentStack, path: str) -> list[dict[str, Any]]:
    """Every row of a paged list route, read as the owner."""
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


def _poll(check: Any, timeout: float, message: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    raise AssertionError(message)


def _new_role(agent: AgentStack, before: set[str]) -> dict[str, Any] | None:
    """The role named :data:`_ROLE` that wasn't on the board before the task."""
    return next(
        (
            identity
            for identity in _listed(agent, f"/v1/projects/{agent.project_id}/identities")
            if identity["id"] not in before
            and str(identity.get("name", "")).strip().lower() == _ROLE.lower()
        ),
        None,
    )


def _ticket_for(agent: AgentStack, role: dict[str, Any]) -> dict[str, Any] | None:
    """The board's ticket assigned to *role*, once one is filed."""
    return next(
        (
            ticket
            for ticket in _listed(agent, f"/v1/projects/{agent.project_id}/tickets")
            if any(
                label.get("key") == "assignee"
                and (
                    label.get("identity_id") == role["id"]
                    or str(label.get("value", "")).lower() == _ROLE.lower()
                )
                for label in ticket.get("labels", [])
            )
        ),
        None,
    )


def _first_worker(agent: AgentStack, ticket_id: str) -> dict[str, Any] | None:
    return next(
        (
            link
            for link in agent.task_session_links(OWNER, ticket_id)
            if link.get("involvement") in WORKER_INVOLVEMENTS
        ),
        None,
    )


@pytest.mark.timeout(int(TASK_TIMEOUT_S) + 300)
def test_a_ticket_filed_to_a_just_made_role_gets_a_worker_within_a_minute(
    agent: AgentStack,
) -> None:
    before = {
        identity["id"] for identity in _listed(agent, f"/v1/projects/{agent.project_id}/identities")
    }
    agent.file_task(
        OWNER,
        "Release notes for the next version",
        f"Your board has no one who writes release notes. Add a new role to your board named "
        f"'{_ROLE}' whose job is writing release notes, then file one ticket to that role: "
        f"write a one-line release note for version {_VERSION}. Let that role do the ticket; "
        "don't write the note yourself.",
    )

    role = _poll(
        lambda: _new_role(agent, before),
        TASK_TIMEOUT_S / 2,
        f"the board never made a {_ROLE!r} role\n{agent.stack.log_tail()}",
    )
    ticket = _poll(
        lambda: _ticket_for(agent, role),
        TASK_TIMEOUT_S / 2,
        f"no ticket was filed to the new role {role['id']}\n{agent.stack.log_tail()}",
    )
    filed_at = float(ticket["created_at"])

    # Read past the bar, so a late worker fails on its timestamp, not on the wait.
    link = _poll(
        lambda: _first_worker(agent, ticket["id"]),
        _WORKER_WITHIN_S * 5,
        f"the new role's ticket {ticket['id']} never got a worker: "
        f"{agent.task_session_links(OWNER, ticket['id'])}\n{agent.stack.log_tail()}",
    )
    waited = float(link["created_at"]) - filed_at
    assert waited <= _WORKER_WITHIN_S, (
        f"the new role's ticket waited {waited:.0f}s for a worker", ticket, link
    )
