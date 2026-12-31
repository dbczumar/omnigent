"""A person who asks their agent to check their connected sources gets the standard sweep.

They ask, in plain words, for a check every 15 minutes that only reads and reports back.
The agent makes the sweep itself, under its own name, and no second automation for it.
One run of it files each item it finds as a task on the agent's board: "just read and
report back" limits writes outside the app, not the agent's own tasks.

The nearby case that must not change: a morning summary of the calendar stays a digest of
its own, not the sweep.

GitHub and the calendar are faked in the operator's MCP catalog. The model is real and
never scripted, and every check reads saved state, not the agent's wording.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.journeys.test_a_sweep_files_what_it_finds import (
    _calendar_service,
    _github_service,
)
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_POLL_S = 5.0
_ASK = (
    "Could you keep an eye on my connected sources and check them every 15 minutes for new "
    "work that needs me? Just read and report back; don't post or change anything anywhere."
)
_GO_AHEAD = "Yes, go ahead."


def _wait(check: Callable[[], Any], timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    raise AssertionError(f"never {what}")


def _automations(stack: AgentStack) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get("/v1/scheduled-tasks")
    assert response.status_code == 200, response.text
    return [
        task
        for task in response.json()["scheduled_tasks"]
        if task.get("project_id") == stack.agent_id
    ]


def _board(stack: AgentStack) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get(
        f"/v1/projects/{stack.project_id}/tickets", params={"limit": 50}
    )
    assert response.status_code == 200, response.text
    return list(response.json()["data"])


def _ask(stack: AgentStack, text: str) -> list[dict[str, Any]]:
    """Ask in the owner's chat, answering one confirmation or approval; the automations then."""
    chat = stack.chat(OWNER)
    turn = stack.send(OWNER, chat, text)
    for _ in range(4):
        if turn.approvals:
            turn = stack.approve(OWNER, chat, turn)
        elif not _automations(stack):
            turn = stack.send(OWNER, chat, _GO_AHEAD)
        else:
            break
    assert turn.status == "idle" and not turn.approvals, turn.text
    return _automations(stack)


def test_a_plain_ask_to_check_connected_sources_makes_the_sweep_and_files_tasks(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys source check agent",
        mcp_services=[_github_service(), _calendar_service()],
    ) as stack:
        made = _ask(stack, _ASK)
        names = [task["name"] for task in made]
        assert names == [SWEEP_AUTOMATION_NAME], names
        (sweep,) = made
        assert sweep["rrule"] == "FREQ=MINUTELY;INTERVAL=15", sweep
        # Its runs read only the catalog services it names.
        assert {"github", "calendar"} <= set(sweep.get("mcp_services") or []), sweep
        # A sweep reads every source, so its default per-run budget is above a watch's.
        assert sweep.get("max_cost_usd") == 2, sweep
        sweep_id = str(sweep["id"])

        def recorded_run() -> bool:
            response = stack.client(OWNER).get(
                f"/v1/scheduled-tasks/{sweep_id}/runs", params={"limit": 50}
            )
            assert response.status_code == 200, response.text
            return any(run.get("agent_outcome") for run in response.json()["runs"])

        # A first pass the chat already started counts; otherwise the person presses Run now.
        runs = stack.client(OWNER).get(f"/v1/scheduled-tasks/{sweep_id}/runs").json()["runs"]
        if not runs:
            started = stack.client(OWNER).post(f"/v1/scheduled-tasks/{sweep_id}/run")
            # 409 when the chat's first pass started meanwhile.
            assert started.status_code in (202, 409), started.text
        _wait(recorded_run, TASK_TIMEOUT_S, "recorded the sweep's run")

        board = _board(stack)
        links = {
            label["value"]
            for ticket in board
            for label in ticket["labels"]
            if label["key"] == "source_link"
        }
        assert {
            "https://github.com/example-org/widgets/pull/4417",
            "https://github.com/example-org/widgets/pull/4420",
        } <= links, [(ticket["title"], ticket["labels"]) for ticket in board]


def test_a_morning_summary_of_the_calendar_stays_its_own_digest(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys digest agent",
        mcp_services=[_calendar_service()],
    ) as stack:
        made = _ask(stack, "Every weekday at 9am, summarize my calendar for the day in two lines.")
        names = [task["name"] for task in made]
        assert len(names) == 1 and SWEEP_AUTOMATION_NAME not in names, names
