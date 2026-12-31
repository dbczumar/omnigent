"""A watch's findings show as task rows on the agent's board, tied to the watch, to someone new.

A person asks the agent in chat to watch their Slack, then presses Run now on that watch.
The fake Slack account holds two direct messages from another person, each with a
permalink, that need a reply. A second person, who never chatted with the agent, reads the
board's Tasks page and must find one task row per message. Each row links its message and
names the watch that found it in its source.

The case runs on a real model with the outside Slack account faked. It asserts the rows a
reader sees, never the model's wording, and skips without a real model like the rest of the
suite.
"""

from __future__ import annotations

import json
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
#: The workspace URL the watch builds message links from; a reserved, non-Slack host.
_WORKSPACE_URL = "https://journeys.slack.example/"
#: Two messages from someone else, each unlike anything the model could know beforehand.
_MARKERS = ("journeys-watch-alpha-5521", "journeys-watch-bravo-5522")
_SOURCE_LABEL = "source"
_SOURCE_LINK_LABEL = "source_link"
_SOURCE_META_LABEL = "task-source-meta"
_SOURCE_KIND_LABEL = "task-source"


def _permalink(ts: str) -> str:
    return f"{_WORKSPACE_URL}archives/{_CHANNEL}/p{ts.replace('.', '')}"


def _slack_service(now: float) -> tuple[FakeMcpService, dict[str, str]]:
    """Slack's Web API with two recent direct messages that need a reply.

    Returns the service and each message's permalink, keyed by its marker.
    """
    messages: list[dict[str, Any]] = []
    links: dict[str, str] = {}
    for index, marker in enumerate(_MARKERS):
        ts = f"{now - 300 + index * 60:.6f}"
        links[marker] = _permalink(ts)
        messages.append(
            {
                "type": "message",
                "user": _SENDER,
                "channel": _CHANNEL,
                "ts": ts,
                "text": f"{marker}: can you look at this before Friday?",
                "permalink": links[marker],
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
                    {
                        "ok": True,
                        "url": _WORKSPACE_URL,
                        "user_id": "U0JOURNEYS00",
                        "team_id": "T0JOURNEYS02",
                    },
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
    """The agent's board tasks as *who* reads them, keyed by the message link each one carries.

    Rows from other boards are skipped, so only this agent's tasks count.
    """
    response = stack.client(who).get(
        "/v1/factory/tasks", params={"show": "all", "project": stack.project_id}
    )
    assert response.status_code == 200, response.text
    found: dict[str, dict[str, Any]] = {}
    for row in response.json()["data"]:
        if row.get("project_id") != stack.project_id:
            continue
        ticket = stack.ticket(who, str(row["id"]))
        labels = {label["key"]: str(label["value"]) for label in ticket.get("labels", [])}
        for link in links:
            if link in labels.get(_SOURCE_LINK_LABEL, ""):
                found[link] = {"ticket": ticket, "labels": labels}
    return found


def test_a_watch_run_findings_show_as_task_rows_a_new_reader_finds(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    # Just before the stack starts, so both messages fall inside the watch's look-back.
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

        # The person presses Run now on the one Slack watch the chat set up.
        watches = [t for t in _automations(stack, OWNER) if "slack" in t.get("mcp_services", [])]
        assert len(watches) == 1, [
            (t.get("name"), t.get("mcp_services")) for t in _automations(stack, OWNER)
        ]
        [watch] = watches
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{watch['id']}/run")
        assert run.status_code == 202, run.text

        # A fresh reader, who never chatted with the agent, reads the board's Tasks page.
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
        expected_source = f"via Slack · {watch['name']}"[:256]
        for marker, link in links.items():
            labels = found[link]["labels"]
            assert labels.get(_SOURCE_KIND_LABEL) == "slack", (marker, labels)
            assert labels.get(_SOURCE_LABEL) == expected_source, (marker, labels)
            meta = json.loads(labels.get(_SOURCE_META_LABEL) or "{}")
            assert meta.get("automation_id") == watch["id"], (marker, meta)
            assert meta.get("automation_name") == watch["name"], (marker, meta)

        assert stack.mcp is not None
        reads = [
            call["arguments"].get("endpoint")
            for call in stack.mcp.calls("slack")
            if call["name"] == "slack_read_api_call"
        ]
        assert "conversations.history" in reads, reads
