"""Journeys: a task a watch files carries the watched message's link and opening words.

A person asks the agent in chat to watch their Slack, then presses Run now on that watch.
The fake Slack account holds one direct message from someone else, with a permalink, that
needs a reply. On the board's Tasks page, the task filed for it must show a Slack source
whose link opens that message and whose quote holds its words, so the reader sees where
the task came from without opening it.

The case runs on a real model with the outside Slack account faked. It asserts what the
Tasks page returns, never the model's wording.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from tests.e2e.journeys.conftest import EDITOR, OWNER
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, ModelGateway, agent_stack

_POLL_S = 5.0
_CHANNEL = "D0JOURNEYS03"
_SENDER = "U0JOURNEYS03"
#: The workspace URL the watch builds message links from; a reserved, non-Slack host.
_WORKSPACE_URL = "https://journeys.slack.example/"
#: The message's words, unlike anything the model could know beforehand.
_MARKER = "journeys-source-charlie-6631"
#: How many rounds of approval cards the owner answers in the setup exchange.
_APPROVAL_ROUNDS = 3


def _slack_service(now: float) -> tuple[FakeMcpService, str]:
    """Slack's Web API with one recent direct message that needs a reply, and its link."""
    ts = f"{now - 240:.6f}"
    link = f"{_WORKSPACE_URL}archives/{_CHANNEL}/p{ts.replace('.', '')}"
    message = {
        "type": "message",
        "user": _SENDER,
        "channel": _CHANNEL,
        "ts": ts,
        "text": f"{_MARKER}: could you send me the rollout notes today?",
        "permalink": link,
    }
    service = FakeMcpService(
        id="slack",
        title="Slack",
        description="Canned Slack workspace for the journeys suite",
        tools={
            "slack_read_api_call": [
                FakeMcpRule(
                    {
                        "ok": True,
                        "channels": [{"id": _CHANNEL, "is_im": True, "user": _SENDER}],
                        "response_metadata": {"next_cursor": ""},
                    },
                    {"endpoint": "users.conversations"},
                ),
                FakeMcpRule(
                    {"ok": True, "messages": [message], "has_more": False},
                    {"endpoint": "conversations.history"},
                ),
                FakeMcpRule(
                    {"ok": True, "messages": {"matches": []}}, {"endpoint": "search.messages"}
                ),
                FakeMcpRule(
                    {
                        "ok": True,
                        "url": _WORKSPACE_URL,
                        "user_id": "U0JOURNEYS00",
                        "team_id": "T0JOURNEYS03",
                    },
                    {"endpoint": "auth.test"},
                ),
            ]
        },
    )
    return service, link


def _board_sources(stack: AgentStack, who: str) -> list[dict[str, Any]]:
    """The source of each task on the agent's board, as *who*'s Tasks page returns it."""
    response = stack.client(who).get(
        "/v1/factory/tasks", params={"show": "all", "project": stack.project_id}
    )
    assert response.status_code == 200, response.text
    return [
        dict(row.get("source") or {})
        for row in response.json()["data"]
        if row.get("project_id") == stack.project_id
    ]


def test_a_watched_message_task_shows_its_link_and_words(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    # Just before the stack starts, so the message falls inside the watch's look-back.
    service, link = _slack_service(time.time() - 60)
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER, "editor": EDITOR},
        agent_name="Journeys test agent",
        mcp_services=[service],
    ) as stack:
        stack.share(EDITOR, "editor")
        chat = stack.chat(OWNER)
        turn = stack.send(
            OWNER,
            chat,
            "Start monitoring my Slack for direct messages that need a reply, "
            "and start the first check now.",
        )
        # The person accepts what the agent asks to set up, as they would in the chat.
        for _ in range(_APPROVAL_ROUNDS):
            if not turn.approvals:
                break
            turn = stack.approve(OWNER, chat, turn)
        assert turn.status == "idle", turn.text

        listed = stack.client(OWNER).get("/v1/scheduled-tasks")
        assert listed.status_code == 200, listed.text
        watches = [
            t for t in listed.json()["scheduled_tasks"] if "slack" in t.get("mcp_services", [])
        ]
        assert len(watches) == 1, [t.get("name") for t in listed.json()["scheduled_tasks"]]
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{watches[0]['id']}/run")
        assert run.status_code == 202, run.text

        # A reader who never chatted with the agent finds the task by the message's link.
        deadline = time.monotonic() + TASK_TIMEOUT_S
        sources: list[dict[str, Any]] = []
        found: dict[str, Any] | None = None
        while time.monotonic() < deadline and found is None:
            sources = _board_sources(stack, EDITOR)
            found = next((s for s in sources if link in str(s.get("url") or "")), None)
            if found is None:
                time.sleep(_POLL_S)

        assert found is not None, (
            f"no task on the Tasks page links the watched message\n{sources}\n"
            f"{stack.stack.log_tail()}"
        )
        assert found.get("kind") == "slack", found
        assert _MARKER in str(found.get("quote") or ""), found
