"""Fixtures for the learning suite: a real model, a throwaway agent and its people.

The suite runs only on a real model. Pipe the key in on stdin and run from a scrubbed
environment, as ``README.md`` here says, so the key stays in memory and nothing of the
developer's leaks in.

Without a key and ``--profile`` every case skips: a mocked model can't show
that the agent learns. Each case boots its own stack, so a lesson can't leak from one
case into another. To prove a case fails on the base revision, run the same command with
``OMNIGENT_COMPAT_SERVER_PYTHON`` and ``OMNIGENT_COMPAT_RUNNER_PYTHON`` set to a venv
built from the base revision.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack, real_model_gateway

#: Throwaway people. The owner is the agent's Manager.
MANAGER = "learning-manager@example.com"
EDITOR = "learning-editor@example.com"
OTHER = "learning-other@example.com"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = Path(__file__).parent
    for item in items:
        if Path(str(item.fspath)).is_relative_to(here):
            item.add_marker(pytest.mark.live)
            item.add_marker(pytest.mark.posix_only)


@pytest.fixture(scope="session")
def gateway(request: pytest.FixtureRequest) -> ModelGateway:
    return real_model_gateway(request.config, "learning")


@pytest.fixture
def agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A fresh agent owned by the Manager, shared with the Editor and another person."""
    with agent_stack(
        tmp_path, gateway, {"manager": MANAGER, "editor": EDITOR, "other": OTHER}
    ) as stack:
        stack.share(EDITOR, "editor")
        stack.share(OTHER, "editor")
        yield stack
