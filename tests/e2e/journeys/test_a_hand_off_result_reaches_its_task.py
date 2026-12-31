"""Journeys: a hand-off's result reaches the task the person's chat filed for it.

The person asks their chat to hand a small piece of work to another of their agents and
report back. The chat files a task for the hand-off on its own board. When the other agent
finishes, that task closes as done, its latest update says what the other agent came up
with ("<agent> finished it: ..."), and one comment from the hand-off result carries it, so
the person sees the answer on the task without opening the other agent's board.

Without the result copy the task still closes, but its latest update stays empty and no
such comment is written, so this case fails.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import CANCELLED, project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.omni_agents.hand_off_link import HAND_OFF_REPORT_ACTOR_NAME
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TURN_TIMEOUT_S, AgentStack, pin_app_model

_RECEIVER = "Docs Writing"
_ASK = (
    f"Hand this to my {_RECEIVER} agent: write a two-sentence summary of what a CSV export "
    "is, and let me know what it comes up with."
)
_APPROVAL_ROUNDS = 3
_POLL_S = 10.0
#: Past the first turn: the receiver starts a worker, does the work and finishes its ticket,
#: then the sync closes the chat's task.
_CLOSE_WITHIN_S = 3 * TURN_TIMEOUT_S
#: The result is written just after the close, so the task is read again for a moment.
_REPORT_S = 60.0


def _new_agent(agent: AgentStack, name: str, instructions: str) -> None:
    """Make and activate an agent as the owner, on the app's model, as the Agents page does."""
    client = agent.client(OWNER)
    created = client.post("/v1/omni-agents", json={"name": name, "instructions": instructions})
    assert created.status_code == 200, created.text
    agent_id = str(created.json()["id"])
    activated = client.post(f"/v1/omni-agents/{agent_id}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(client, agent_id, agent.gateway)


def _say(agent: AgentStack, session_id: str, text: str) -> str:
    """Send *text* as the owner, approving any card the agent raises; return its replies."""
    turn = agent.send(OWNER, session_id, text)
    replies = [turn.text]
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, session_id, turn)
        replies.append(turn.text)
    assert turn.status != "failed", f"the turn failed: {replies}\n{agent.stack.log_tail()}"
    return "\n".join(replies)


def _labels(ticket: dict[str, Any]) -> dict[str, str]:
    return {str(label.get("key")): str(label.get("value", "")) for label in ticket["labels"]}


def _tickets(agent: AgentStack) -> list[dict[str, Any]]:
    """Every ticket on the main agent's board, as the owner lists it."""
    found: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(
            f"/v1/projects/{agent.project_id}/tickets",
            params={"limit": 100, **({"after": after} if after else {})},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        found.extend(body.get("data", []))
        after = body.get("next_cursor")
        if not after:
            return found


def _hand_off_tasks(agent: AgentStack, chat_id: str) -> list[dict[str, Any]]:
    """The chat's tasks handed to the receiver."""
    return [
        ticket
        for ticket in _tickets(agent)
        if _labels(ticket).get(HANDED_OFF_LABEL) == _RECEIVER
        and _labels(ticket).get(HAND_OFF_CHAT_LABEL, chat_id) == chat_id
    ]


def _cancelled_stage_ids(agent: AgentStack) -> set[str]:
    project = SqlAlchemyProjectStore(agent.stack.database_uri).get(agent.project_id, user_id=OWNER)
    assert project is not None
    stages = project_stages(factory_settings(project.config)).stages
    return {stage.id for stage in stages if stage.is_complete and stage.outcome == CANCELLED}


def _with_report(agent: AgentStack, ticket_id: str) -> dict[str, Any]:
    """The closed task, read again until its latest update is written or a moment passes."""
    deadline = time.monotonic() + _REPORT_S
    task = agent.ticket(OWNER, ticket_id)
    while not task.get("latest_update") and time.monotonic() < deadline:
        time.sleep(_POLL_S)
        task = agent.ticket(OWNER, ticket_id)
    return task


def _wait_closed(agent: AgentStack, chat_id: str, said: str) -> dict[str, Any]:
    """The chat's hand-off task once it reaches an end stage."""
    deadline = time.monotonic() + _CLOSE_WITHIN_S
    tasks: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        tasks = _hand_off_tasks(agent, chat_id)
        # The board's listing carries no completion date, only a ticket read does.
        closed = [
            read
            for read in (agent.ticket(OWNER, str(task["id"])) for task in tasks)
            if read.get("completed_at") is not None
        ]
        if closed:
            return _with_report(agent, str(closed[0]["id"]))
        time.sleep(_POLL_S)
    assert tasks, (
        f"the chat never filed a task handed to {_RECEIVER}; it said:\n{said}\n"
        f"{agent.stack.log_tail()}"
    )
    raise AssertionError(
        f"the hand-off task never closed: "
        f"{[(task['id'], task.get('stage_id'), task.get('labels')) for task in tasks]}\n"
        f"The chat said:\n{said}\n{agent.stack.log_tail()}"
    )


@pytest.mark.timeout(int(TURN_TIMEOUT_S * (_APPROVAL_ROUNDS + 1) + _CLOSE_WITHIN_S) + 600)
def test_a_hand_off_result_reaches_the_chats_task(agent: AgentStack) -> None:
    _new_agent(
        agent,
        _RECEIVER,
        "Writes short product docs. Answer tasks briefly and finish them.",
    )
    chat = agent.chat(OWNER)
    said = _say(agent, chat, _ASK)

    task = _wait_closed(agent, chat, said)
    seen = (
        f"stage={task.get('stage_id')} latest_update={task.get('latest_update')!r}\n"
        f"{agent.stack.log_tail()}"
    )
    assert task.get("stage_id") not in _cancelled_stage_ids(agent), (
        f"the hand-off task was cancelled, not done: {seen}"
    )
    latest = str(task.get("latest_update") or "")
    assert latest.startswith(f"{_RECEIVER} finished it:"), (
        f"the task's latest update doesn't carry the receiver's result: {seen}"
    )
    assert "csv" in latest.lower(), f"the latest update doesn't read as the result: {seen}"
    reports = [
        comment
        for comment in agent.comments(OWNER, str(task["id"]))
        if comment.get("system_actor") == HAND_OFF_REPORT_ACTOR_NAME
    ]
    assert len(reports) == 1, (
        f"expected one hand-off result comment on the task, saw {len(reports)}: "
        f"{[str(comment.get('text'))[:200] for comment in reports]}\n{seen}"
    )
