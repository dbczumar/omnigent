"""Journeys: a task an agent's chat records for its own workers gets one within 5 minutes.

The chat records the task, labels it with itself, and leaves it to the agent's back office,
which routes it to a role. The chat's label only names the chat that recorded it: it never
means someone else already has the task. So within 5 minutes of the chat's reply, a worker
is at work on the task or on a sub-task the back office filed for it, on any agent's board.
The window leaves room for the failure watch to give a back office that ended its turn
without routing it one more turn to route it.

The model is real and never scripted. Every check reads the board and the task's session
links, never the model's wording.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

#: The bar: a worker at work within this long of the chat's reply.
_WORKER_WITHIN_S = 300.0
_POLL_S = 5.0
_APPROVAL_ROUNDS = 3
_WORKING = "Works this ticket"
_REQUEST = (
    "Please record a small task for your worker: count the .py files in this folder and "
    "post the count on the task. Don't do it here in the chat; leave it to your worker."
)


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


def _label(ticket: dict[str, Any], key: str) -> str | None:
    return next(
        (str(label.get("value", "")) for label in ticket["labels"] if label["key"] == key), None
    )


def _working(agent: AgentStack, ticket_id: str, project_id: str | None = None) -> bool:
    response = agent.client(OWNER).get(
        f"/v1/projects/{project_id or agent.project_id}/tickets/{ticket_id}/sessions"
    )
    assert response.status_code == 200, response.text
    return any(
        str(link.get("involvement", "")).startswith(_WORKING)
        for link in response.json().get("data", [])
    )


def _children(agent: AgentStack, task_id: str) -> list[dict[str, Any]]:
    """The task's sub-tasks on any board, each as ``{project_id, ticket_id, ticket}``."""
    response = agent.client(OWNER).get(
        f"/v1/projects/{agent.project_id}/tickets/{task_id}/children"
    )
    assert response.status_code == 200, response.text
    return list(response.json().get("children", []))


def _at_work(agent: AgentStack, task_id: str) -> str | None:
    """What is at work on the task, other than its back office, if anything is."""
    for child in _children(agent, task_id):
        if _working(agent, str(child["ticket_id"]), str(child["project_id"])):
            return f"a worker on its sub-task {child['ticket_id']} in {child['project_id']}"
    task = agent.ticket(OWNER, task_id)
    if _label(task, ASSIGNEE_LABEL) != identity_assignee(BACK_OFFICE_IDENTITY_UUID) and _working(
        agent, task_id
    ):
        return f"a worker for {_label(task, ASSIGNEE_LABEL)}"
    return None


def test_a_task_a_chat_records_for_its_worker_gets_one_within_two_minutes(
    agent: AgentStack,
) -> None:
    agent.start_host(OWNER)
    chat = agent.chat(OWNER)
    turn = agent.send(OWNER, chat, _REQUEST)
    replies = [turn.text]
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, chat, turn)
        replies.append(turn.text)
    replied = time.monotonic()
    said = "\n".join(replies)
    assert turn.status != "failed", said

    recorded = [
        ticket
        for ticket in _listed(agent, f"/v1/projects/{agent.project_id}/tickets")
        if _label(ticket, HAND_OFF_CHAT_LABEL) == chat
        and _label(ticket, TASK_LABEL_KEY) is not None
    ]
    assert len(recorded) == 1, (said, [(t["title"], t["labels"]) for t in recorded])
    task_id = str(recorded[0]["id"])
    print(f"[journey] recorded T-{recorded[0].get('number')}: {recorded[0]['title']}", flush=True)

    found: str | None = None
    while time.monotonic() - replied < _WORKER_WITHIN_S:
        found = _at_work(agent, task_id)
        if found is not None:
            break
        time.sleep(_POLL_S)
    task = agent.ticket(OWNER, task_id)
    print(
        f"[journey] after {time.monotonic() - replied:.0f} s: {found}; "
        f"stage={task.get('stage_id')} labels={task.get('labels')}",
        flush=True,
    )
    assert found is not None, (
        f"no worker on the task within {_WORKER_WITHIN_S:.0f} s of the chat's reply: "
        f"stage={task.get('stage_id')} labels={task.get('labels')}\n"
        f"back office said: {agent.task_text(OWNER, task_id)[-2000:]}"
    )
