"""Fixtures for the learning suite: a real model, a throwaway agent and its people.

The suite runs only on a real model. Name the gateway the way the rest of ``tests/e2e``
does, and run from a scrubbed environment so nothing of the developer's leaks in::

    env -i PATH="$PATH" LANG=C.UTF-8 HOME="$(mktemp -d)" TMPDIR="$(mktemp -d)" \\
        .venv/bin/python -m pytest tests/e2e/learning -m live \\
        --llm-api-key "$KEY" --profile <profile> --model <model>

Without ``--llm-api-key`` and ``--profile`` every case skips: a mocked model can't show
that the agent learns. Each case boots its own stack, so a lesson can't leak from one
case into another. To prove a case fails on the base revision, run the same command with
``OMNIGENT_COMPAT_SERVER_PYTHON`` and ``OMNIGENT_COMPAT_RUNNER_PYTHON`` set to a venv
built from the base revision.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests._helpers.system_config import system_config_isolation_unavailable
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack, gateway_from_options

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
    found = gateway_from_options(
        request.config.getoption("--profile"),
        request.config.getoption("--llm-api-key"),
        request.config.getoption("--model"),
    )
    if found is None:
        pytest.skip("the learning suite needs a real model: pass --llm-api-key and --profile")
    for cli in ("claude", "tmux"):
        if shutil.which(cli) is None:
            pytest.skip(f"the learning suite needs {cli} on PATH")
    unavailable = system_config_isolation_unavailable()
    if unavailable:
        pytest.skip(f"needs private /etc for the CLIs: {unavailable}")
    return found


@pytest.fixture
def agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A fresh agent owned by the Manager, shared with the Editor and another person."""
    with agent_stack(
        tmp_path, gateway, {"manager": MANAGER, "editor": EDITOR, "other": OTHER}
    ) as stack:
        stack.share(EDITOR, "editor")
        stack.share(OTHER, "editor")
        yield stack
