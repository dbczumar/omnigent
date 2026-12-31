"""A hand-off to an agent whose Claude was restarted is still recorded and acknowledged.

The person's chat hands a task to a helper agent, and the helper records it and tells the
chat. Then the helper's Claude is closed while its runner stays bound, as a crashed or
reaped pane leaves it. The next hand-off relaunches Claude under that runner. The new
Claude still has the task and reply tools, so it records the second task and tells the
chat too, and the chat never gets a "Hand-off failed" notice.

It runs the real server, host and Claude Code on a real model, and asserts what the app
shows: the helper's board and the messages that reach the chat, never the model's wording.
"""

from __future__ import annotations

import json
import time
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TURN_TIMEOUT_S, AgentStack, pin_app_model

_HELPER = "Notes Helper"
_POLL_S = 5.0
_APPROVAL_ROUNDS = 3
#: The helper's reply reaches the chat after the chat's own turn has ended.
_ACK_S = TURN_TIMEOUT_S
_PEER_PREFIX = "[Message from session "


def _helper(agent: AgentStack) -> str:
    """A second agent of the owner's, live and on the app's model; returns its board."""
    client = agent.client(OWNER)
    created = client.post(
        "/v1/omni-agents",
        json={"name": _HELPER, "instructions": "You write short release notes when asked."},
    )
    assert created.status_code == 200, created.text
    agent_id = str(created.json()["id"])
    activated = client.post(f"/v1/omni-agents/{agent_id}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(client, agent_id, agent.gateway)
    return str(created.json()["project_id"])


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


def _board(agent: AgentStack, board: str) -> list[str]:
    return [str(ticket["id"]) for ticket in _listed(agent, f"/v1/projects/{board}/tickets")]


def _items(agent: AgentStack, session_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/sessions/{session_id}")
    response.raise_for_status()
    return list(response.json().get("items", []))


def _peer_messages(agent: AgentStack, session_id: str) -> int:
    """How many messages another session sent the chat."""
    return sum(
        1
        for item in _items(agent, session_id)
        if item.get("type") == "message"
        and _PEER_PREFIX in json.dumps((item.get("data") or {}).get("content"))
    )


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


def _hand_off(agent: AgentStack, chat: str, board: str, what: str) -> str:
    """Hand *what* to the helper; wait for its task and its reply. Returns the new task."""
    before = set(_board(agent, board))
    acks = _peer_messages(agent, chat)
    said = _say(agent, chat, f"Hand this to {_HELPER}: {what} Don't write it yourself.")
    deadline = time.monotonic() + _ACK_S
    new: set[str] = set()
    while time.monotonic() < deadline:
        new = set(_board(agent, board)) - before
        if new and _peer_messages(agent, chat) > acks:
            return sorted(new)[0]
        time.sleep(_POLL_S)
    raise AssertionError(
        f"the helper {'never replied' if new else 'recorded no task'}\nThe chat said:\n{said}\n"
        f"{agent.stack.log_tail()}"
    )


def _close_claude(agent: AgentStack, board: str, ticket_id: str) -> None:
    """Close the Claude terminals of the helper's session on *ticket_id*; its runner stays."""
    client = agent.client(OWNER)
    sessions = [
        str(link["session_id"])
        for link in _listed(agent, f"/v1/projects/{board}/tickets/{ticket_id}/sessions")
    ]
    closed = 0
    for session_id in sessions:
        for terminal in _listed(agent, f"/v1/sessions/{session_id}/resources/terminals"):
            response = client.delete(
                f"/v1/sessions/{session_id}/resources/terminals/{terminal['id']}"
            )
            assert response.status_code in (200, 204), response.text
            closed += 1
    assert closed, f"the helper's sessions {sessions} had no Claude terminal to close"


def test_a_hand_off_after_the_helpers_claude_restarts_is_still_acknowledged(
    agent: AgentStack,
) -> None:
    board = _helper(agent)
    chat = agent.chat(OWNER)

    first = _hand_off(
        agent, chat, board, "write a three-line release note for version 2.4 of the export tool."
    )
    _close_claude(agent, board, first)
    _hand_off(
        agent, chat, board, "write a three-line release note for version 2.5 of the export tool."
    )

    notices = [
        item
        for item in _items(agent, chat)
        if "Hand-off failed" in json.dumps(item.get("data") or {})
    ]
    assert not notices, notices
