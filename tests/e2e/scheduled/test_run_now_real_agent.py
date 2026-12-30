"""Run it now" in an agent's chat starts the automation's own run, with no inline search.

A real Omni agent on a real model. The person's first request sets up an automation, and
the second asks for a check now. The second turn must call ``sys_scheduled_task_run`` for
that automation, and the automation must record a run. The agent must not search the
sources itself in the chat.

Runs only on a real model, through the learning suite's harness: pass ``--llm-api-key`` and
``--profile``, from a scrubbed environment. Without them, or until that harness is on this
branch, the test skips.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

_stack = pytest.importorskip("tests.e2e.learning._stack")

MANAGER = "run-now-manager@example.com"
_SEARCH_MARKERS = ("slack", "search")


@pytest.fixture(scope="module")
def gateway(request: pytest.FixtureRequest) -> object:
    found = _stack.gateway_from_options(
        request.config.getoption("--profile"),
        request.config.getoption("--llm-api-key"),
        request.config.getoption("--model"),
    )
    if found is None:
        pytest.skip("the run-now e2e needs a real model: pass --llm-api-key and --profile")
    return found


@pytest.fixture
def agent(gateway: object, tmp_path: Path) -> Iterator[object]:
    with _stack.agent_stack(tmp_path, gateway, {"manager": MANAGER}) as stack:
        yield stack


def test_run_it_now_starts_the_automations_run_without_an_inline_search(agent: object) -> None:
    chat = agent.chat(MANAGER)
    agent.send(
        MANAGER,
        chat,
        "Set up a weekly check on Mondays at 9am named Status check that summarizes open tasks.",
    )
    listed = agent.client(MANAGER).get("/v1/scheduled-tasks").json()["scheduled_tasks"]
    [task] = [t for t in listed if t.get("name") == "Status check"]

    turn = agent.send(MANAGER, chat, "Start the first check now!")
    calls = agent.tool_calls(MANAGER, chat)
    run_calls = [c for c in calls if c["name"] == "sys_scheduled_task_run"]
    assert run_calls, turn.text
    assert task["id"] in str(run_calls[-1]["arguments"])
    # The chat says it is checking; it does not search the sources itself.
    assert not [
        c for c in calls if any(marker in str(c["name"]).lower() for marker in _SEARCH_MARKERS)
    ], calls

    runs = agent.client(MANAGER).get(f"/v1/scheduled-tasks/{task['id']}/runs").json()["runs"]
    assert runs, "the automation recorded no run"
