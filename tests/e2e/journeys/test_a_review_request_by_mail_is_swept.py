"""A review request on a code host the GitHub connection can't read still becomes a task.

The pull request lives on another code host, so only its notification mail says it's
waiting on the owner. After one sweep run, the board has a task for it, linked to the pull
request on that host. A nearby case stays as it was: a review request on github.com in the
same sweep gets its own task.

Mail and GitHub are faked in the operator's MCP catalog. The model is real and never
scripted, and every check reads saved state.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME
from omnigent.omni_agents.sweep import SWEEP_PROMPT, SWEEP_RRULE
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.journeys.test_a_sweep_files_what_it_finds import (
    _PULLS,
    _REPO,
    _board,
    _chat_agent_id,
    _first_run,
    _github_service,
)
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_OTHER_HOST_PULL = "https://git.example.net/example-org/billing/pull/88"


def _mail_service() -> FakeMcpService:
    """Mail with one review-request notification from a code host other than github.com."""
    message = {
        "id": "journeys-review-mail-1",
        "threadId": "journeys-review-mail-1",
        "from": "Code review <noreply@git.example.net>",
        "to": OWNER,
        "subject": "[example-org/billing] Review requested: Split the invoice exporter (#88)",
        "snippet": "teammate-journeys requested your review on this pull request.",
        "body": (
            "teammate-journeys requested your review on example-org/billing#88.\n\n"
            f"View it: {_OTHER_HOST_PULL}\n"
        ),
        "labelIds": ["INBOX", "UNREAD"],
    }
    return FakeMcpService(
        id="gmail",
        title="Gmail",
        description="Canned mailbox for the journeys suite",
        tools={
            "gmail_search": [FakeMcpRule({"messages": [message]})],
            "gmail_message_get": [FakeMcpRule(message)],
        },
    )


def _make_sweep(stack: AgentStack) -> str:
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
            "mcp_services": ["github", "gmail"],
            "max_cost_usd": 2.0,
        },
    )
    assert created.status_code == 200, created.text
    return str(created.json()["id"])


def _links(board: list[dict[str, Any]]) -> set[str]:
    return {
        label["value"]
        for ticket in board
        for label in ticket["labels"]
        if label["key"] == "source_link"
    }


def test_a_review_request_on_another_code_host_is_filed_from_its_mail(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys mail sweep agent",
        mcp_services=[_github_service(), _mail_service()],
    ) as stack:
        sweep_id = _make_sweep(stack)
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{sweep_id}/run")
        assert run.status_code == 202, run.text

        first = _first_run(stack, sweep_id)
        board = _board(stack)
        links = _links(board)
        seen = (first, [(ticket["title"], ticket["labels"]) for ticket in board])
        assert _OTHER_HOST_PULL in links, seen
        # The github.com review requests in the same sweep keep their own tasks.
        pulls = {f"https://github.com/{_REPO}/pull/{number}" for number in _PULLS}
        assert pulls <= links, seen
