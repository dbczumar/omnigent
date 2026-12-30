"""A task the person calls urgent in the chat is an Urgent ticket, and so is its work.

Runs like the back-office test: a real server, no LLM, and each session calling the tool
gateway the way its tool bridge does. The front lead records "urgent: …" from the chat
with priority urgent; the ticket is Urgent and its back office starts on it. The work it
files under the task carries the priority, and that work's worker starts. This server has
no host, so the turns those workers get wait in memory; the server test of the same path
reads them ("Priority: Urgent.").
"""

from __future__ import annotations

import json
from typing import Any

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.priority import PRIORITY_URGENT
from tests.e2e.test_omni_agent_back_office_e2e import _bound, _worker
from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)
from tests.e2e.test_omni_agent_roles_e2e import _tool


def _ticket(served: Server, project_id: str, ticket_id: str) -> dict[str, Any]:
    read = served.http.get(f"/v1/projects/{project_id}/tickets/{ticket_id}")
    assert read.status_code == 200, read.text
    return read.json()


def test_urgent_in_the_chat_files_an_urgent_task_and_its_work_stays_urgent(
    server: Server,  # noqa: F811
) -> None:
    created = server.http.post(
        "/v1/projects",
        json={
            "name": "Omni",
            "config": {
                "omni_agent": {"v": 1, "instructions": "Keep the sign-in service running."},
                "host_type": "managed",
            },
        },
    )
    assert created.status_code == 200, created.text
    agent = created.json()["id"]
    activated = server.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text

    # The person says "urgent: sign-in is down"; the front lead records it as Urgent.
    front = _session_in(server, agent)
    receipt = json.loads(
        _tool(
            server,
            front,
            "omni_task_record",
            title="Sign-in is down",
            details="They said it's urgent.",
            priority="urgent",
        )
    )
    task = receipt["id"]
    assert _ticket(server, agent, task)["priority"] == PRIORITY_URGENT

    # The back office starts on it, and files the work at the task's priority.
    office = _bound(server, _worker(server, agent, task, BACK_OFFICE_IDENTITY_UUID))
    role = json.loads(
        _tool(
            server,
            office,
            "identity_create",
            name="On-call",
            instructions="Restore the sign-in service.",
        )
    )
    child = json.loads(
        _tool(
            server,
            office,
            "ticket_create",
            title="Restore sign-in",
            labels=[{"key": "assignee", "value": "On-call"}],
            priority=_ticket(server, agent, task)["priority"],
        )
    )
    _tool(server, office, "ticket_child_place", ticket_id=task, child_ticket_id=child["id"])
    assert _ticket(server, agent, child["id"])["priority"] == PRIORITY_URGENT
    assert _worker(server, agent, child["id"], role["id"])
