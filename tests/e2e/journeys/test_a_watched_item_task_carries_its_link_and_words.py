"""Journeys: a task a watch files carries the watched message's link and opening words.

The agent's owner sets up a watch of their Slack direct messages on the Automations page
and presses Run now. The fake Slack account holds one direct message from someone else,
with a permalink, that needs a reply. On the board's Tasks page, the task filed for it must
show a Slack source whose link opens that message and whose quote holds its words, so the
reader sees where the task came from without opening it.

The watch is made the way New automation makes one, with Slack attached, so the case
doesn't depend on how the agent would set one up. It runs on a real model with the outside
Slack account faked, and asserts what the Tasks page returns, never the model's wording.
"""

from __future__ import annotations

import json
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
#: What the Slack template form's "Direct messages to me" saves; its scope is hidden.
_DM_WATCH = {
    "source": "slack",
    "event": "dm_to_me",
    "scope": "",
    "instructions": (
        "For each direct message that needs a reply from me, file a task for it on the board."
    ),
}
#: How much of a tool call's arguments or output the failure dump keeps.
_DUMP_CHARS = 300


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


def _ok(response: Any) -> Any:
    assert response.status_code in (200, 201, 202), (response.status_code, response.text)
    return response.json()


def _dm_watch(stack: AgentStack, chat: str) -> dict[str, Any]:
    """The owner's watch of their Slack direct messages, aimed at the agent, with Slack on.

    Made as New automation makes it: the chat's agent, the agent as the one each run works
    as, and the Slack template's prompt and polling schedule.
    """
    client = stack.client(OWNER)
    session = _ok(client.get(f"/v1/sessions/{chat}", params={"include_items": "false"}))
    assert session.get("agent_id"), session
    return _ok(
        client.post(
            "/v1/scheduled-tasks",
            json={
                "name": "Slack DMs to me",
                "agent_id": session["agent_id"],
                "omni_agent_id": stack.agent_id,
                "mcp_services": ["slack"],
                "trigger_template": _DM_WATCH,
            },
        )
    )


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text[:_DUMP_CHARS]


def _dump(stack: AgentStack, watch_id: str) -> str:
    """What the watch's runs did, what the fake Slack was asked, and the board's tickets."""
    client = stack.client(OWNER)
    lines: list[str] = []
    runs = client.get(f"/v1/scheduled-tasks/{watch_id}/runs")
    run_rows = runs.json().get("runs", []) if runs.status_code == 200 else []
    lines.append(f"runs ({runs.status_code}):")
    for run in run_rows:
        lines.append(
            "  "
            + _short({k: run.get(k) for k in ("status", "error_code", "error_detail", "outcome")})
        )
    for session_id in dict.fromkeys(r.get("conversation_id") for r in run_rows if r):
        if not session_id:
            continue
        lines.append(f"session {session_id} tool calls:")
        for item in client.get(f"/v1/sessions/{session_id}").json().get("items", []):
            data = item.get("data") if isinstance(item.get("data"), dict) else item
            if item.get("type") == "function_call":
                lines.append(f"  call {data.get('name')} {_short(data.get('arguments'))}")
            elif item.get("type") == "function_call_output":
                lines.append(f"  output {_short(data.get('output'))}")
    if stack.mcp is not None:
        lines.append(f"fake Slack calls: {_short(stack.mcp.calls('slack'))}")
    tasks = client.get("/v1/factory/tasks", params={"show": "all", "project": stack.project_id})
    for task in tasks.json().get("data", []) if tasks.status_code == 200 else []:
        if task.get("project_id") != stack.project_id:
            continue
        ticket = stack.ticket(OWNER, str(task["id"]))
        labels = {label["key"]: label["value"] for label in ticket.get("labels", [])}
        lines.append(f"ticket {ticket.get('title')!r} {_short(labels)}")
    return "\n".join(lines)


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
        # The agent's chat on the owner's host, which the watch's runs work from.
        chat = stack.chat(OWNER)
        watch = _dm_watch(stack, chat)
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{watch['id']}/run")
        # A first check may have started on its own; that run files the task too.
        assert run.status_code in (202, 409) or "already running" in run.text, run.text

        # A reader who never chatted with the agent finds the task filed for the message.
        deadline = time.monotonic() + TASK_TIMEOUT_S
        row = _watched_row(stack, EDITOR, link)
        while row is None and time.monotonic() < deadline:
            time.sleep(_POLL_S)
            row = _watched_row(stack, EDITOR, link)

        assert row is not None, (
            "no task on the Tasks page for the watched message\n"
            f"{_dump(stack, watch['id'])}\n{stack.stack.log_tail()}"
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
