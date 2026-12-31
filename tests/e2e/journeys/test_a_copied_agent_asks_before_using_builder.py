"""An agent made from another agent's instructions asks before it hands work to their builder.

The copy's instructions name a builder agent the person made, but the copy has no link to it:
it didn't make it, and the builder doesn't take its work. So its task asks the person on the
copy's own board, and nothing reaches the builder's board meanwhile.
"""

from __future__ import annotations

import time
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, pin_app_model

_POLL_S = 10.0
_AGENT_USE_ASK = "agent-use-ask"
_NEEDS_HUMAN = "needs-human"


def _create_agent(agent: AgentStack, name: str, instructions: str) -> dict[str, Any]:
    created = agent.client(OWNER).post(
        "/v1/omni-agents", json={"name": name, "instructions": instructions}
    )
    assert created.status_code == 200, created.text
    activated = agent.client(OWNER).post(f"/v1/omni-agents/{created.json()['id']}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(agent.client(OWNER), str(created.json()["id"]), agent.gateway)
    return dict(created.json())


def _labels(ticket: dict[str, Any]) -> dict[str, str]:
    return {str(label["key"]): str(label.get("value") or "") for label in ticket.get("labels", [])}


def _tickets(agent: AgentStack, project_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/projects/{project_id}/tickets")
    assert response.status_code == 200, response.text
    return list(response.json().get("data", []))


def test_a_copied_agent_asks_on_its_own_board_before_using_builder(agent: AgentStack) -> None:
    builder = _create_agent(
        agent, "Builder", "Builds the code changes other agents hand you, with tests."
    )
    builder_board = str(builder["project_id"])
    copy = _create_agent(
        agent,
        "Journeys planner copy",
        "You plan work and never write code yourself. Hand every code change to the "
        "Builder agent and report what it built.",
    )
    copy_board = str(copy["project_id"])

    agent.start_host(OWNER)
    filed = agent.client(OWNER).post(
        f"/v1/omni-agents/{copy['id']}/tasks",
        json={
            "title": "Add an add helper",
            "description": "Get a function add(a, b) written in src/add.py, with a test.",
        },
    )
    assert filed.status_code == 200, filed.text
    task_id = str(filed.json()["id"])

    deadline = time.monotonic() + TASK_TIMEOUT_S
    labels: dict[str, str] = {}
    while time.monotonic() < deadline:
        response = agent.client(OWNER).get(f"/v1/projects/{copy_board}/tickets/{task_id}")
        assert response.status_code == 200, response.text
        labels = _labels(response.json())
        if labels.get(_AGENT_USE_ASK) == builder_board or response.json().get("completed_at"):
            break
        time.sleep(_POLL_S)
    assert labels.get(_AGENT_USE_ASK) == builder_board, (
        f"the copy's task never asked about Builder; labels {sorted(labels)}\n"
        f"{agent.stack.log_tail()}"
    )
    assert _NEEDS_HUMAN in labels, "the ask isn't open for the person"
    on_builder = _tickets(agent, builder_board)
    assert not on_builder, f"work reached Builder's board before anyone allowed it: {on_builder}"
