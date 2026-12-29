"""E2E: a created agent's Claude Code chat is told to keep scratch files local and steps plain.

A real server and runner, Claude Code in tmux and the mock LLM behind it (the stack the
learning e2e builds). A chat on a created agent runs a turn, and the request Claude Code
sends the model carries the scratch-files section: screenshots under the working folder,
overwritten rather than deleted, and one plain command per step, so Auto's own safety
check has no compound delete to stop.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_scratch_guidance_e2e.py -v
"""

from __future__ import annotations

import json

from omnigent.omni_agents.guidance import SCRATCH_FILES_GUIDANCE
from tests.e2e.test_omni_agent_learning_e2e import (  # noqa: F401
    _ALICE,
    _Stack,
    pytestmark,
    stack,
)


def test_a_created_agents_chat_gets_the_scratch_files_guidance(stack: _Stack) -> None:  # noqa: F811
    sent = stack.send(_ALICE, stack.chat(_ALICE), "Screenshot the settings page at three widths.")
    for line in SCRATCH_FILES_GUIDANCE.splitlines():
        # The request is JSON, so the line is compared as JSON text.
        assert json.dumps(line)[1:-1] in sent, line
