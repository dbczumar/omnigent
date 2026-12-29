"""E2E: a created agent's Claude Code chat is told to attach its deliverables to their task.

A real server and runner, Claude Code in tmux and the mock LLM behind it (the stack the
learning e2e builds). A chat on a created agent runs a turn, and the request Claude Code
sends the model carries the deliverables section: a report, doc or screenshot the work
makes is saved under the working folder and attached to its task's ticket, so it shows
under the task's "Files it made", and scratch files stay off.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_deliverables_guidance_e2e.py -v
"""

from __future__ import annotations

import json

from omnigent.omni_agents.guidance import DELIVERABLES_GUIDANCE
from tests.e2e.test_omni_agent_learning_e2e import (  # noqa: F401
    _ALICE,
    _Stack,
    pytestmark,
    stack,
)


def test_a_created_agents_chat_gets_the_deliverables_guidance(stack: _Stack) -> None:  # noqa: F811
    sent = stack.send(_ALICE, stack.chat(_ALICE), "Write a one-page report on the release.")
    for line in DELIVERABLES_GUIDANCE.splitlines():
        # The request is JSON, so the line is compared as JSON text.
        assert json.dumps(line)[1:-1] in sent, line
