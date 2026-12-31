"""A watch's findings show on the Tasks page, each with its trigger and source, to someone new.

A person asks the agent in chat to watch their Slack, and presses Run now on the watch it
sets up. The first run finds two direct messages that need a reply and answers each in one
line. Each finding must leave a task row on the agent's board that links the message and
names the watch that found it. A second person, who never chatted with the agent, reads
the Tasks page and finds both rows.

The case runs on a real model, and the outside Slack account is faked. It asserts the rows
a reader sees, never the model's wording, and skips without a real model like the rest of
the suite.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from tests.e2e.journeys.conftest import EDITOR, OWNER
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import (
    TASK_TIMEOUT_S,
    AgentStack,
    ModelGateway,
    agent_stack,
)

_POLL_S = 5.0
_CHANNEL = "D0JOURNEYS02"
_SENDER = "U0JOURNEYS02"
#: Two messages from someone else, each unlike anything the model could know beforehand.
_MARKERS = ("journeys-watch-alpha-5521", "journeys-watch-bravo-5522")
_LINK_HOST = "https://journeys.example.slack.com/archives"


def _message_link(ts: str) -> str:
    return f"{_LINK_HOST}/{_CHANNEL}/p{ts.replace('.', '')}"


def _slack_service(now: float) -> tuple[FakeMcpService, dict[str, str]]:
    """Slack's Web API with two recent direct messages that need a reply.

    Returns the service and each message's link, keyed by its marker.
    """
    messages: list[dict[str, Any]] = []
    links: dict[str, str] = {}
    for index, marker in enumerate(_MARKERS):
        ts = f"{now - 300 + index * 60:.6f}"
        links[marker] = _message_link(ts)
        messages.append(
            {
                "type": "message",
                "user": _SENDER,
                "channel": _CHANNEL,
                "ts": ts,
                "text": f"{marker}: can you look at this before Friday? {links[marker]}",
            }
        )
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
                    {"ok": True, "messages": messages, "has_more": False},
                    {"endpoint": "conversations.history"},
                ),
                FakeMcpRule(
                    {"ok": True, "messages": {"matches": []}}, {"endpoint": "search.messages"}
                ),
                FakeMcpRule(
                    {"ok": True, "user_id": "U0JOURNEYS00", "team_id": "T0JOURNEYS02"},
                    {"endpoint": "auth.test"},
                ),
            ]
        },
    )
    return service, links


def _automations(stack: AgentStack, who: str) -> list[dict[str, Any]]:
    """The automations *who* can see, as the Automations page lists them."""
    response = stack.client(who).get("/v1/scheduled-tasks")
    assert response.status_code == 200, response.text
    return list(response.json()["scheduled_tasks"])


def _board_rows_by_link(
    stack: AgentStack, who: str, links: list[str]
) -> dict[str, dict[str, Any]]:
    """The board's tasks as *who* reads them, keyed by the message link each one's source names."""
    response = stack.client(who).get(
        "/v1/factory/tasks", params={"show": "all", "project": stack.project_id}
    )
    assert response.status_code == 200, response.text
    found: dict[str, dict[str, Any]] = {}
    for row in response.json()["data"]:
        ticket = stack.ticket(who, str(row["id"]))
        labels = {label["key"]: str(label["value"]) for label in ticket.get("labels", [])}
        for link in links:
            if link in labels.get("source_link", ""):
                found[link] = {**ticket, "labels_by_key": labels}
    return found


def test_a_watch_run_findings_show_as_task_rows_a_new_reader_finds(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    # Just before the stack starts, so both messages fall inside the first run's look-back.
    service, links = _slack_service(time.time() - 60)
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
        assert turn.status == "idle", turn.text

        # The person presses Run now on the automation the chat set up.
        watches = [t for t in _automations(stack, OWNER) if "slack" in t.get("mcp_services", [])]
        assert watches, [
            (t.get("name"), t.get("mcp_services")) for t in _automations(stack, OWNER)
        ]
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{watches[0]['id']}/run")
        assert run.status_code == 202, run.text

        # A fresh reader, who never chatted with the agent, reads the Tasks page.
        deadline = time.monotonic() + TASK_TIMEOUT_S
        found: dict[str, dict[str, Any]] = {}
        while time.monotonic() < deadline:
            found = _board_rows_by_link(stack, EDITOR, list(links.values()))
            if all(link in found for link in links.values()):
                break
            time.sleep(_POLL_S)

        missing = [marker for marker, link in links.items() if link not in found]
        assert not missing, (
            f"no task row for the findings {missing} on the Tasks page, as a reader sees it\n"
            f"{stack.stack.log_tail()}"
        )
        for marker, link in links.items():
            ticket = found[link]
            source = ticket["labels_by_key"].get("source", "")
            assert source.startswith("via "), (marker, ticket["labels_by_key"])

        assert stack.mcp is not None
        reads = [
            call["arguments"].get("endpoint")
            for call in stack.mcp.calls("slack")
            if call["name"] == "slack_read_api_call"
        ]
        assert "conversations.history" in reads, reads
