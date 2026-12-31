"""A person with GitHub and a calendar connected sees each thing waiting on them as a task.

Two review requests and one invite are waiting. After one run of the agent's sweep, the
agent's board has a task for each, linked to where it came from, as soon as that run is
recorded: the tasks don't wait on each item's deeper read, so a budget can't stop them. A
sweep its cost budget stops is shown as not succeeded.

GitHub and the calendar are faked in the operator's MCP catalog, so the server doesn't list
GitHub as connected and the agent reads it with its own tools. The model is real and never
scripted, and every check reads saved state, not the agent's wording.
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
from tests.e2e.learning._stack import (
    TASK_TIMEOUT_S,
    AgentStack,
    ModelGateway,
    agent_stack,
)

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_POLL_S = 5.0
_REPO = "example-org/widgets"
_PULLS = {
    4417: "Fix the retry backoff in the uploader",
    4420: "Add upload latency metrics",
}
_INVITE = "Uploader design review"


def _pull(number: int, title: str) -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "html_url": f"https://github.com/{_REPO}/pull/{number}",
        "state": "open",
        "user": {"login": "teammate-journeys"},
        "requested_reviewers": [{"login": "journeys-owner"}],
        "repository_url": f"https://api.github.com/repos/{_REPO}",
    }


def _github_service() -> FakeMcpService:
    """GitHub with two open pull requests waiting on the owner's review."""
    pulls = [_pull(number, title) for number, title in _PULLS.items()]
    return FakeMcpService(
        id="github",
        title="GitHub",
        description="Canned GitHub account for the journeys suite",
        tools={
            "github_search_pull_requests": [
                FakeMcpRule({"total_count": len(pulls), "items": pulls}),
            ],
            "github_get_pull_request": [
                FakeMcpRule({**pull, "body": "Ready for review."}, {"number": pull["number"]})
                for pull in pulls
            ],
            "github_get_me": [FakeMcpRule({"login": "journeys-owner"})],
        },
    )


def _calendar_service() -> FakeMcpService:
    """A calendar with one invite still waiting on the owner's reply."""
    start = time.strftime("%Y-%m-%dT15:00:00Z", time.gmtime(time.time() + 2 * 86400))
    invite = {
        "id": "journeys-invite-1",
        "summary": _INVITE,
        "start": {"dateTime": start},
        "organizer": {"email": "teammate@example.com"},
        "attendees": [{"email": OWNER, "self": True, "responseStatus": "needsAction"}],
        "htmlLink": "https://calendar.example.com/event?eid=journeys-invite-1",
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


def _make_sweep(stack: AgentStack, *, max_cost_usd: float) -> str:
    """The agent's sweep, as the server adds it, reading the two fake accounts: its id."""
    host_id = stack.start_host(OWNER)
    created = stack.client(OWNER).post(
        "/v1/scheduled-tasks",
        json={
            "name": SWEEP_AUTOMATION_NAME,
            "prompt": SWEEP_PROMPT,
            "rrule": SWEEP_RRULE,
            "omni_agent_id": stack.agent_id,
            "agent_id": _chat_agent_id(stack),
            "host_id": host_id,
            "workspace": str(stack.stack.workspace),
            "session_mode": "new",
            "mcp_services": ["github", "calendar"],
            "max_cost_usd": max_cost_usd,
        },
    )
    assert created.status_code == 200, created.text
    return str(created.json()["id"])


def _first_run(stack: AgentStack, sweep_id: str) -> dict[str, Any]:
    """The sweep's own run once its outcome is recorded (item runs come after it)."""

    def recorded() -> dict[str, Any] | None:
        response = stack.client(OWNER).get(
            f"/v1/scheduled-tasks/{sweep_id}/runs", params={"limit": 50}
        )
        assert response.status_code == 200, response.text
        runs = response.json()["runs"]
        first = runs[-1] if runs else None  # newest first
        return first if first and first.get("agent_outcome") else None

    return _wait(recorded, TASK_TIMEOUT_S, "recorded the sweep run's outcome")


def _board(stack: AgentStack) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get(
        f"/v1/projects/{stack.project_id}/tickets", params={"limit": 50}
    )
    assert response.status_code == 200, response.text
    return list(response.json()["data"])


def test_one_sweep_run_puts_each_review_and_invite_on_the_board(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys sweep agent",
        mcp_services=[_github_service(), _calendar_service()],
    ) as stack:
        sweep_id = _make_sweep(stack, max_cost_usd=2.0)
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{sweep_id}/run")
        assert run.status_code == 202, run.text

        first = _first_run(stack, sweep_id)
        # Read as soon as the sweep's own run is recorded, before its items have run.
        board = _board(stack)
        links = {
            label["value"]
            for ticket in board
            for label in ticket["labels"]
            if label["key"] == "source_link"
        }
        pulls = {f"https://github.com/{_REPO}/pull/{number}" for number in _PULLS}
        assert pulls <= links, (first, [(t["title"], t["labels"]) for t in board])
        assert any(_INVITE.casefold() in ticket["title"].casefold() for ticket in board), [
            ticket["title"] for ticket in board
        ]
        assert len(board) == 3, [ticket["title"] for ticket in board]


def test_a_sweep_its_budget_stops_is_not_shown_as_succeeded(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys sweep agent",
        mcp_services=[_github_service(), _calendar_service()],
    ) as stack:
        # Below what one turn on the app's model costs, so the budget stops the run.
        sweep_id = _make_sweep(stack, max_cost_usd=0.01)
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{sweep_id}/run")
        assert run.status_code == 202, run.text

        first = _first_run(stack, sweep_id)
        assert first["status"] != "succeeded", first
        assert first["error_code"] == "cost_budget_reached", first
