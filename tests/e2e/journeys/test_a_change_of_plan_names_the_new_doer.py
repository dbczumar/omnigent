"""A change of plan in the chat: the task the person moved reads as moved, not as failed.

The person has the agent's chat hand a task to one helper agent, then says another helper
should do it instead. The chat and its tasks must agree on who does the work: the chat
shows the first task moved to the second helper, under its new task, and never says the
first task couldn't be finished.

It runs the real server, host and Claude Code on a real model, and asserts the lines the
app posts in the chat, never the model's wording.
"""

from __future__ import annotations

import time
from typing import Any

from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TURN_TIMEOUT_S, AgentStack, pin_app_model

_POLL_S = 2.0


def _helper(agent: AgentStack, name: str, instructions: str) -> str:
    """A second agent of the owner's, live and on the app's model; returns its name."""
    client = agent.client(OWNER)
    created = client.post("/v1/omni-agents", json={"name": name, "instructions": instructions})
    assert created.status_code == 200, created.text
    agent_id = str(created.json()["id"])
    activated = client.post(f"/v1/omni-agents/{agent_id}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(client, agent_id, agent.gateway)
    return name


def _outcome_lines(agent: AgentStack, session_id: str) -> list[dict[str, Any]]:
    """The task outcome lines the app posted in the chat, oldest first."""
    response = agent.client(OWNER).get(f"/v1/sessions/{session_id}")
    response.raise_for_status()
    lines = []
    for item in response.json().get("items", []):
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        if item.get("type") == "resource_event" and data.get("event_type") == (
            TASK_OUTCOME_EVENT_TYPE
        ):
            lines.append(dict(data.get("resource") or {}))
    return lines


def test_a_task_moved_to_another_helper_reads_as_moved(agent: AgentStack) -> None:
    first = _helper(agent, "Notes Helper", "You write short release notes when asked.")
    second = _helper(agent, "Docs Helper", "You write short docs and release notes when asked.")
    chat = agent.chat(OWNER)

    turn = agent.send(
        OWNER,
        chat,
        f"Hand this to {first}: write a three-line release note for version 2.4 of the "
        "export tool. Don't write it yourself.",
    )
    assert turn.status != "failed", turn.text
    turn = agent.send(
        OWNER,
        chat,
        f"Change of plan: {second} should write that release note instead of {first}. "
        f"Move it to {second} and close the one with {first}.",
    )
    assert turn.status != "failed", turn.text

    deadline = time.monotonic() + TURN_TIMEOUT_S
    moved: list[dict[str, Any]] = []
    while time.monotonic() < deadline and not moved:
        moved = [
            line
            for line in _outcome_lines(agent, chat)
            if line.get("outcome") == "rerouted" and second in str(line.get("text"))
        ]
        if not moved:
            time.sleep(_POLL_S)
    lines = _outcome_lines(agent, chat)
    assert moved, f"no line moved the task to {second}\n{lines}\n{agent.stack.log_tail()}"
    # The moved task is the one this line names: it must not also read as failed.
    moved_task = str(moved[0]["text"]).split(" ", 1)[0]
    assert not [
        line
        for line in lines
        if str(line.get("text")).startswith(f"{moved_task} couldn't be finished")
    ], lines
