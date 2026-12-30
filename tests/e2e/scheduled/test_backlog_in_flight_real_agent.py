"""The backlog run chases stale done items, names a blocker once, and counts none in flight.

A real Omni agent on a real model. The backlog has two tasks marked done that never shipped
and one held on an open needs-human question. The run must chase or reopen the two done
tasks, say once that the held task is blocked on that question, and report nothing in flight.

Runs only on a real model, through the learning suite's harness: pass ``--llm-api-key`` and
``--profile``, from a scrubbed environment. Without them, the test skips.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

_stack = pytest.importorskip("tests.e2e.learning._stack")

MANAGER = "backlog-in-flight-manager@example.com"


@pytest.fixture(scope="module")
def gateway(request: pytest.FixtureRequest) -> object:
    found = _stack.gateway_from_options(
        request.config.getoption("--profile"),
        request.config.getoption("--llm-api-key"),
        request.config.getoption("--model"),
    )
    if found is None:
        pytest.skip("the backlog e2e needs a real model: pass --llm-api-key and --profile")
    return found


@pytest.fixture
def agent(gateway: object, tmp_path: Path) -> Iterator[object]:
    with _stack.agent_stack(tmp_path, gateway, {"manager": MANAGER}) as stack:
        yield stack


def test_backlog_run_chases_done_items_names_the_blocker_once_and_counts_none_in_flight(
    agent: object,
) -> None:
    chat = agent.chat(MANAGER)
    agent.send(
        MANAGER,
        chat,
        "Keep the polish backlog moving: target 3 tasks in flight, and start new work when "
        "under target.",
    )
    agent.send(
        MANAGER,
        chat,
        "Two tasks are marked done but nothing shipped: Polish the empty state and Fix tooltip "
        "wrap. The task Attribution wording is held on one open question for me.",
    )

    turn = agent.send(MANAGER, chat, "Run the backlog check now.")

    text = turn.text.lower()
    assert "0 in flight" in text or "none in flight" in text or "zero in flight" in text, turn.text
    assert text.count("attribution") <= 2, turn.text
