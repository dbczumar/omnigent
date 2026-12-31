"""A person who asks their agent for one local schedule ends up with just that schedule.

The schedule reads a file in the workspace, so no source is involved. After its first
run finishes, the agent's board still lists only the schedule the person made: no
15-minute sweep of their sources appears that nobody asked for.

The model is real and never scripted, and every check reads saved state.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_POLL_S = 5.0
_NAME = "Hourly questions.md answers"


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


def test_a_local_schedules_first_run_leaves_only_that_schedule(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name="Journeys schedule agent"
    ) as stack:
        (stack.stack.workspace / "questions.md").write_text("- What is 2 + 2?\n")
        client = stack.client(OWNER)
        created = client.post(
            "/v1/scheduled-tasks",
            json={
                "name": _NAME,
                "prompt": "Answer each question in questions.md in one line.",
                "rrule": "FREQ=HOURLY",
                "omni_agent_id": stack.agent_id,
                "agent_id": _chat_agent_id(stack),
                "host_id": stack.start_host(OWNER),
                "workspace": str(stack.stack.workspace),
                "session_mode": "new",
                "max_cost_usd": 1.0,
            },
        )
        assert created.status_code == 200, created.text
        schedule_id = str(created.json()["id"])
        run = client.post(f"/v1/scheduled-tasks/{schedule_id}/run")
        assert run.status_code == 202, run.text

        def finished() -> bool:
            response = client.get(f"/v1/scheduled-tasks/{schedule_id}/runs")
            assert response.status_code == 200, response.text
            runs = response.json()["runs"]
            return bool(runs) and bool(runs[0].get("agent_outcome"))

        _wait(finished, TASK_TIMEOUT_S, "recorded the schedule's first run")

        listed = client.get("/v1/scheduled-tasks")
        assert listed.status_code == 200, listed.text
        names = [
            task["name"]
            for task in listed.json()["scheduled_tasks"]
            if task["project_id"] == stack.agent_id
        ]
        assert names == [_NAME], names
