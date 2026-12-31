"""A person with a calendar connected sees an invite's task named for what they need to do.

One invite with a long event link is waiting on their reply. After one sweep run and the
invite's own run, the board has one task for it, titled by what to do ("RSVP to…") with
no link in it, the link kept as where it came from, and the run's outcome names that title.

The calendar is faked in the operator's MCP catalog. The model is real and never scripted,
and every check reads saved state.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME
from omnigent.omni_agents.sweep import SWEEP_PROMPT, SWEEP_RRULE
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_POLL_S = 5.0
_SUMMARY = "Platform Offsite"
# As long as a real calendar's event links, so a title cut from the item would show it.
_LINK = "https://calendar.example.com/calendar/event?eid=" + "am91cm5leXMtb2Zmc2l0ZQ" * 4
# What a task for an invite is titled by: a verb for answering it.
_ANSWER_VERBS = {"rsvp", "reply", "respond", "answer", "accept", "decline", "confirm"}


def _calendar_service() -> FakeMcpService:
    start = time.strftime("%Y-%m-%dT15:00:00Z", time.gmtime(time.time() + 3 * 86400))
    invite = {
        "id": "journeys-offsite-1",
        "summary": _SUMMARY,
        "start": {"dateTime": start},
        "organizer": {"email": "teammate@example.com"},
        "attendees": [{"email": OWNER, "self": True, "responseStatus": "needsAction"}],
        "htmlLink": _LINK,
    }
    return FakeMcpService(
        id="calendar",
        title="Calendar",
        description="Canned calendar for the journeys suite",
        tools={
            "calendar_event_list": [FakeMcpRule({"items": [invite]})],
            "calendar_event_get": [FakeMcpRule(invite)],
        },
    )


def _chat_agent_id(stack: AgentStack) -> str:
    """The agent the owner's chat with the Omni Agent runs as, which its automations name."""
    chat = stack.chat(OWNER)
    response = stack.client(OWNER).get(f"/v1/sessions/{chat}")
    assert response.status_code == 200, response.text
    return str(response.json()["agent_id"])


def _wait(check: Callable[[], Any], timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    raise AssertionError(f"never {what}")


def _runs(stack: AgentStack, sweep_id: str) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get(
        f"/v1/scheduled-tasks/{sweep_id}/runs", params={"limit": 50}
    )
    assert response.status_code == 200, response.text
    return list(response.json()["runs"])


def _board(stack: AgentStack) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get(
        f"/v1/projects/{stack.project_id}/tickets", params={"limit": 50}
    )
    assert response.status_code == 200, response.text
    return list(response.json()["data"])


def test_an_invites_task_is_titled_by_what_to_do_and_its_outcome_names_it(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys invite agent",
        mcp_services=[_calendar_service()],
    ) as stack:
        created = stack.client(OWNER).post(
            "/v1/scheduled-tasks",
            json={
                "name": SWEEP_AUTOMATION_NAME,
                "prompt": SWEEP_PROMPT,
                "rrule": SWEEP_RRULE,
                "omni_agent_id": stack.agent_id,
                "agent_id": _chat_agent_id(stack),
                "host_id": stack.start_host(OWNER),
                "workspace": str(stack.stack.workspace),
                "session_mode": "new",
                "mcp_services": ["calendar"],
                "max_cost_usd": 1.0,
            },
        )
        assert created.status_code == 200, created.text
        sweep_id = str(created.json()["id"])
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{sweep_id}/run")
        assert run.status_code == 202, run.text

        # The sweep's own run and then the invite's run, each with its outcome recorded.
        def both_recorded() -> list[dict[str, Any]] | None:
            runs = _runs(stack, sweep_id)
            done = [found for found in runs if found.get("agent_outcome")]
            return done if len(done) >= 2 else None

        runs = _wait(both_recorded, 2 * TASK_TIMEOUT_S, "recorded the invite's own run")
        board = _board(stack)
        assert len(board) == 1, [ticket["title"] for ticket in board]
        (task,) = board
        title = task["title"]
        assert "http" not in title.casefold(), title
        assert title.split()[0].strip(".,:").casefold() in _ANSWER_VERBS, title
        links = {label["value"] for label in task["labels"] if label["key"] == "source_link"}
        assert links == {_LINK}, task["labels"]
        outcomes = [found["agent_outcome"] for found in runs]
        assert any(title in outcome for outcome in outcomes), (title, outcomes)
