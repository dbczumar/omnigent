"""A change of plan in the chat: the task the person moved reads as moved, not as failed.

The person has the agent's chat hand a task to one helper agent, then says another helper
should do it instead. The chat and its tasks must agree on who does the work: the chat
shows the first task moved to the second helper (under its new task when the chat
recorded that first) and never says the first task couldn't be finished.

It runs the real server, host and Claude Code on a real model, and asserts the lines the
app posts in the chat, never the model's wording.
"""

from __future__ import annotations

import re
import time
from typing import Any

from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, pin_app_model

_POLL_S = 5.0
_APPROVAL_ROUNDS = 3
#: How long after the chat's turn its line may take: it is written as the task is closed.
_LINE_S = 120.0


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


def _say(agent: AgentStack, session_id: str, text: str) -> str:
    """Send *text* as the owner, approving any card the agent raises; return its replies."""
    turn = agent.send(OWNER, session_id, text)
    replies = [turn.text]
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, session_id, turn)
        replies.append(turn.text)
    assert turn.status != "failed", "\n".join(replies)
    return "\n".join(replies)


def test_a_task_moved_to_another_helper_reads_as_moved(agent: AgentStack) -> None:
    first = _helper(agent, "Notes Helper", "You write short release notes when asked.")
    second = _helper(agent, "Docs Helper", "You write short docs and release notes when asked.")
    chat = agent.chat(OWNER)

    said = _say(
        agent,
        chat,
        f"Hand this to {first}: write a three-line release note for version 2.4 of the "
        "export tool. Don't write it yourself.",
    )
    said += "\n" + _say(
        agent,
        chat,
        f"Change of plan: {second} should write that release note instead of {first}. "
        f"Move it to {second} and close the one with {first}.",
    )

    # Only the moved line's own shape: a "Change of plan" line is rerouted too. It names
    # the new task only when the chat recorded it before closing the old one.
    shape = re.compile(rf"(T-\d+) moved to {re.escape(second)}(?: \((T-\d+)\))?\.")
    deadline = time.monotonic() + _LINE_S
    moved = None
    while moved is None:
        lines = _outcome_lines(agent, chat)
        moved = next(
            (
                found
                for line in lines
                if line.get("outcome") == "rerouted"
                and (found := shape.fullmatch(str(line.get("text"))))
            ),
            None,
        )
        if moved is not None or time.monotonic() > deadline:
            break
        time.sleep(_POLL_S)
    assert moved is not None, (
        f"no line moved the task to {second}\n{lines}\nThe chat said:\n{said}\n"
        f"{agent.stack.log_tail()}"
    )
    assert moved.group(2) is None or moved.group(1) != moved.group(2), moved.group(0)
    # The moved task must not also read as failed.
    assert not [
        line
        for line in lines
        if line.get("outcome") == "cancelled"
        and str(line.get("text")).startswith(f"{moved.group(1)} ")
    ], lines
