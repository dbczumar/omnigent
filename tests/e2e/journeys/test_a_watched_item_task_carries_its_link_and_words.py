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

import json
import re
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
#: Words a paraphrased quote still keeps.
_TOPIC = "rollout notes"
_SOURCE_LINK_LABEL = "source_link"
#: The name the product gives an agent's sweep of all its connected sources.
_SWEEP_NAME = "Find work from connected sources"
#: How a watch of the person's direct messages names what it watches.
_DIRECT_MESSAGES = re.compile(r"\bDMs?\b|direct message", re.IGNORECASE)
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
        "text": f"Could you send me the {_MARKER} rollout notes today?",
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


def _is_slack_watch(automation: dict[str, Any]) -> bool:
    """Whether *automation* is a Slack watch, by its name, prompt or trigger, not the sweep.

    Its listed services may leave Slack out, so they aren't relied on. The sweep is told
    apart the way the product marks it, by its name, as ``automations.is_sweep`` does;
    that helper isn't on every base this case runs against.
    """
    if str(automation.get("name") or "").strip().casefold() == _SWEEP_NAME.casefold():
        return False
    said = " ".join(
        (
            str(automation.get("name") or ""),
            str(automation.get("prompt") or ""),
            json.dumps(automation.get("trigger_config") or {}),
        )
    )
    return "slack" in said.casefold()


def _watched_row(stack: AgentStack, who: str, link: str) -> dict[str, Any] | None:
    """The agent's board task filed for the watched message, as *who*'s Tasks page lists it.

    Found by the link the watch records on its ticket, or the message's words in the
    ticket's title or description, so a base without task sources still finds it.
    """
    response = stack.client(who).get(
        "/v1/factory/tasks", params={"show": "all", "project": stack.project_id}
    )
    assert response.status_code == 200, response.text
    for row in response.json()["data"]:
        if row.get("project_id") != stack.project_id:
            continue
        ticket = stack.ticket(who, str(row["id"]))
        labels = {label["key"]: str(label["value"]) for label in ticket.get("labels", [])}
        text = f"{ticket.get('title') or ''}\n{ticket.get('description') or ''}"
        if link in labels.get(_SOURCE_LINK_LABEL, "") or link in text or _MARKER in text:
            return row
    return None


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
        automations = list(listed.json()["scheduled_tasks"])
        # The person asked about direct messages; a watch of mentions alongside it is fine.
        # By name first, since a mentions watch's prompt may name direct messages too.
        slack = [t for t in automations if _is_slack_watch(t)]
        watches = [t for t in slack if _DIRECT_MESSAGES.search(str(t.get("name") or ""))] or [
            t for t in slack if _DIRECT_MESSAGES.search(str(t.get("prompt") or ""))
        ]
        assert len(watches) == 1, (
            "no Slack DM watch" if not watches else "more than one Slack DM watch",
            [(t.get("name"), t.get("mcp_services")) for t in automations],
        )
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{watches[0]['id']}/run")
        # The chat may have started the first check already; that run files the task too.
        assert run.status_code == 202 or (
            run.status_code == 409 or "already running" in run.text
        ), run.text

        # A reader who never chatted with the agent finds the task filed for the message.
        deadline = time.monotonic() + TASK_TIMEOUT_S
        row = _watched_row(stack, EDITOR, link)
        while row is None and time.monotonic() < deadline:
            time.sleep(_POLL_S)
            row = _watched_row(stack, EDITOR, link)

        assert row is not None, (
            f"no task on the Tasks page for the watched message\n{stack.stack.log_tail()}"
        )
        source = row.get("source")
        assert source is not None, ("no source on the watched message's task", row)
        assert source.get("kind") == "slack", ("the source isn't Slack", source)
        assert link in str(source.get("url") or ""), (
            "the source doesn't link the message",
            source,
        )
        quote = str(source.get("quote") or "")
        assert _MARKER in quote or _TOPIC in quote.lower(), (
            "the source doesn't quote the message",
            source,
        )
