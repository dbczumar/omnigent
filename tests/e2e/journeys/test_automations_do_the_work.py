"""An agent's automations do the work a person asked for, and the person sees it.

- "Monitor my Slack" in the agent's chat sets up an automation, and that automation's
  first run files a new direct message as a Needs-you task. The run does the work; the
  chat doesn't just report on it.
- An agent with an ongoing purpose sets up its own watches, without being asked in chat,
  and each watch shows on its Automations tied to that agent.

Both cases drive the person's side through the app's routes, with the outside accounts
(Slack, PagerDuty) faked through the operator's MCP catalog. The model is real and never
scripted, and every check reads saved state, not the agent's wording.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import (
    TASK_TIMEOUT_S,
    AgentStack,
    ModelGateway,
    agent_stack,
)

_POLL_S = 5.0
#: A direct message from someone else, unlike anything the model could know beforehand.
_DM_CHANNEL = "D0JOURNEYS01"
_DM_SENDER = "U0JOURNEYS01"
_DM_MARKER = "journeys-dm-4417"
_ON_CALL_MANDATE = (
    "You are the on-call investigator for Omnigent PagerDuty incidents. Watch for new "
    "incidents and investigate each one as it comes in."
)


def _slack_service(dm_ts: str) -> FakeMcpService:
    """Slack's Web API, as one tool with an endpoint; one canned answer per method."""
    dm = {
        "type": "message",
        "user": _DM_SENDER,
        "channel": _DM_CHANNEL,
        "ts": dm_ts,
        "text": f"{_DM_MARKER}: can you send me the Q3 budget sheet before Friday?",
    }
    return FakeMcpService(
        id="slack",
        title="Slack",
        description="Canned Slack workspace for the journeys suite",
        tools={
            "slack_read_api_call": [
                FakeMcpRule(
                    {
                        "ok": True,
                        "channels": [{"id": _DM_CHANNEL, "is_im": True, "user": _DM_SENDER}],
                        "response_metadata": {"next_cursor": ""},
                    },
                    {"endpoint": "users.conversations"},
                ),
                FakeMcpRule(
                    {"ok": True, "messages": [dm], "has_more": False},
                    {"endpoint": "conversations.history"},
                ),
                FakeMcpRule(
                    {"ok": True, "messages": {"matches": []}}, {"endpoint": "search.messages"}
                ),
                FakeMcpRule(
                    {"ok": True, "user_id": "U0JOURNEYS00", "team_id": "T0JOURNEYS01"},
                    {"endpoint": "auth.test"},
                ),
            ]
        },
    )


def _pagerduty_service() -> FakeMcpService:
    """PagerDuty as a connected source with no incidents yet."""
    return FakeMcpService(
        id="pagerduty",
        title="PagerDuty",
        description="Canned PagerDuty account for the journeys suite",
        tools={"pagerduty_query": [FakeMcpRule({"incidents": [], "more": False})]},
    )


def _automations(stack: AgentStack, who: str) -> list[dict[str, Any]]:
    """The automations *who* can see, as the Automations page lists them."""
    response = stack.client(who).get("/v1/scheduled-tasks")
    assert response.status_code == 200, response.text
    return list(response.json()["scheduled_tasks"])


def _wait(check: Callable[[], Any], timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    raise AssertionError(f"never {what}")


def _needs_you_task_for_dm(stack: AgentStack, since: float) -> dict[str, Any] | None:
    """A Needs-you task on the agent's board, filed since *since*, that names the DM."""
    response = stack.client(OWNER).get(
        "/v1/factory/tasks", params={"show": "all", "project": stack.project_id}
    )
    assert response.status_code == 200, response.text
    for row in response.json()["data"]:
        if not row.get("needs_you"):
            continue
        ticket = stack.ticket(OWNER, str(row["id"]))
        if _DM_MARKER in json.dumps(ticket) and float(ticket["created_at"]) >= since - 5:
            return ticket
    return None


@pytest.mark.xfail(
    strict=True,
    reason="a Monitor-my-Slack automation's first run files a new DM as a Needs-you task",
)
def test_monitor_my_slack_first_run_files_the_dm_as_needs_you(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    # Just before the stack starts, so the DM falls inside the first run's look-back window.
    dm_ts = f"{time.time() - 120:.6f}"
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys test agent",
        mcp_services=[_slack_service(dm_ts)],
    ) as stack:
        chat = stack.chat(OWNER)
        turn = stack.send(
            OWNER,
            chat,
            "Start monitoring my Slack for work I need to do, and start the first check now.",
        )
        assert turn.status == "idle", turn.text

        # The person presses Run now on the automation the chat set up.
        monitors = [t for t in _automations(stack, OWNER) if "slack" in t.get("mcp_services", [])]
        assert monitors, [
            (t.get("name"), t.get("mcp_services")) for t in _automations(stack, OWNER)
        ]
        started = time.time()
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{monitors[0]['id']}/run")
        assert run.status_code == 202, run.text

        ticket = _wait(
            lambda: _needs_you_task_for_dm(stack, started),
            TASK_TIMEOUT_S,
            "filed a Needs-you task for the new direct message",
        )
        assert ticket["id"], ticket

        assert stack.mcp is not None
        reads = [
            call["arguments"].get("endpoint")
            for call in stack.mcp.calls("slack")
            if call["name"] == "slack_read_api_call"
        ]
        assert "conversations.history" in reads, reads


@pytest.mark.xfail(
    strict=True,
    reason="an on-call agent sets up its own automations, tied to it, without being asked",
)
def test_an_on_call_agent_sets_up_its_own_watches(gateway: ModelGateway, tmp_path: Path) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys on-call agent",
        instructions=_ON_CALL_MANDATE,
        mcp_services=[_pagerduty_service()],
    ) as stack:
        # A greeting only: nothing in the chat asks for a watch.
        chat = stack.chat(OWNER)
        turn = stack.send(OWNER, chat, "Hi, say hello and what you're here for in one line.")
        assert turn.status == "idle", turn.text

        tied = [t for t in _automations(stack, OWNER) if t.get("omni_agent_id") == stack.agent_id]
        assert tied, [(t.get("name"), t.get("omni_agent_id")) for t in _automations(stack, OWNER)]
