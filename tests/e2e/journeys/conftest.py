"""Fixtures for the journeys suite: critical agent behaviors, as a person sees them.

Each case runs a real server and host, Claude Code on a real model, and throwaway people
driving their side through the app's routes (the stack in ``tests/e2e/learning/_stack``).
It asserts the outcome the person sees, not the agent's wording. Run it like the learning
suite, from a scrubbed environment::

    env -i PATH="$PATH" LANG=C.UTF-8 HOME="$(mktemp -d)" TMPDIR="$(mktemp -d)" \\
        .venv/bin/python -m pytest tests/e2e/journeys -m live \\
        --llm-api-key "$KEY" --profile <profile> --model databricks-claude-opus-5-5

Every agent runs on the app's model and effort (``APP_MODEL``, ``APP_EFFORT``); another
``--model`` fails the run, and each case's log prints the model it ran on. Without a real
model every case skips. A case whose fix hasn't merged is a strict xfail
naming its ticket, so it fails the run once it starts passing, and moves out then.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack, real_model_gateway

#: Throwaway people. The owner is the agent's Manager.
OWNER = "journeys-owner@example.com"
EDITOR = "journeys-editor@example.com"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = Path(__file__).parent
    for item in items:
        if Path(str(item.fspath)).is_relative_to(here):
            item.add_marker(pytest.mark.live)
            item.add_marker(pytest.mark.posix_only)


@pytest.fixture(scope="session")
def gateway(request: pytest.FixtureRequest) -> ModelGateway:
    return real_model_gateway(request.config, "journeys")


@pytest.fixture
def agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A fresh agent owned by its own throwaway owner, shared with an Editor."""
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER, "editor": EDITOR}, agent_name="Journeys test agent"
    ) as stack:
        stack.share(EDITOR, "editor")
        yield stack
