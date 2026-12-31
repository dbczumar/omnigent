"""Journeys: a finished hand-off leaves nothing stuck and nothing waiting on either board.

The person asks their chat to hand a small piece of work to another of their agents. Once
the other agent finishes, the chat's task closes as done. A few failure-watch passes later,
that task and every ticket on the other agent's board carry no Stuck flag, no question for
the person and no wait: the work is over, so nothing is left to ask about or wait on.

A Stuck flag raised while the work ran (a board role that found no host, say) used to
outlive the close, so the done task still showed a stuck notice and an open question.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from omnigent.factory.stall import NEEDS_HUMAN_LABEL, WAITING_LABEL
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.journeys.test_a_hand_off_result_reaches_its_task import (
    _APPROVAL_ROUNDS,
    _ASK,
    _CLOSE_WITHIN_S,
    _RECEIVER,
    _labels,
    _new_agent,
    _say,
    _wait_closed,
)
from tests.e2e.learning._stack import TURN_TIMEOUT_S, AgentStack

#: What a closed ticket must not carry: the watch's flag, its roll-up, a question, a wait.
_SETTLED_LABELS = frozenset({"stuck", "stuck-via", NEEDS_HUMAN_LABEL, WAITING_LABEL})
#: Three of the failure watch's timer passes, so a flag it would raise has had its chance.
_WATCH_PASSES_S = 200.0


def _board_tickets(agent: AgentStack, project_id: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(
            f"/v1/projects/{project_id}/tickets",
            params={"limit": 100, **({"after": after} if after else {})},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        found.extend(body.get("data", []))
        after = body.get("next_cursor")
        if not after:
            return found


def _receiver_board(agent: AgentStack) -> str:
    response = agent.client(OWNER).get("/v1/omni-agents")
    assert response.status_code == 200, response.text
    ids = [
        str(row["id"]) for row in response.json().get("data", []) if row.get("name") == _RECEIVER
    ]
    assert len(ids) == 1, f"expected one {_RECEIVER} agent, saw {ids}"
    return ids[0]


def _unsettled(ticket: dict[str, Any]) -> dict[str, str]:
    return {key: value for key, value in _labels(ticket).items() if key in _SETTLED_LABELS}


@pytest.mark.timeout(
    int(TURN_TIMEOUT_S * (_APPROVAL_ROUNDS + 1) + _CLOSE_WITHIN_S + _WATCH_PASSES_S) + 600
)
def test_a_finished_hand_off_is_stuck_on_nothing(agent: AgentStack) -> None:
    _new_agent(
        agent,
        _RECEIVER,
        "Writes short product docs. Answer tasks briefly and finish them.",
    )
    chat = agent.chat(OWNER)
    said = _say(agent, chat, _ASK)
    task = _wait_closed(agent, chat, said)
    time.sleep(_WATCH_PASSES_S)

    task = agent.ticket(OWNER, str(task["id"]))
    seen = f"stage={task.get('stage_id')} labels={task.get('labels')}\n{agent.stack.log_tail()}"
    assert task.get("completed_at") is not None, f"the chat's task reopened: {seen}"
    assert not _unsettled(task), f"the done task still carries a flag or wait: {seen}"
    assert task.get("ask") is None, f"the done task still asks the person something: {seen}"

    receiver = _receiver_board(agent)
    flagged = [
        (ticket.get("number"), ticket.get("stage_id"), _unsettled(ticket))
        for ticket in _board_tickets(agent, receiver)
        if _unsettled(ticket)
    ]
    assert not flagged, (
        f"{_RECEIVER}'s board still has flagged or waiting tickets: {flagged}\n"
        f"{agent.stack.log_tail()}"
    )
