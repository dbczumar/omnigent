"""E2E: a created agent's chat is told to end a quick answer with the answer, not a tracking line.

A real server and runner, Claude Code in tmux and the mock LLM behind it (the stack the
learning e2e builds). A chat on a created agent runs a quick question, and the request
Claude Code sends the model names the quick-answers skill and carries no closing line
about tracking. The "track this" override stays in the same request, so a person can still
ask for a task.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_quick_answer_e2e.py -v
"""

from __future__ import annotations

import json

from omnigent.omni_agents.guidance import TRACK_OVERRIDE
from tests.e2e.test_omni_agent_learning_e2e import (  # noqa: F401
    _ALICE,
    _Stack,
    pytestmark,
    stack,
)

#: Closing lines a quick answer used to end with. None may reach the model.
_TRAILER_PHRASES = ("Happy to help!", "Nothing to keep track of")


def test_a_quick_answer_chat_is_sent_without_a_tracking_trailer(stack: _Stack) -> None:  # noqa: F811
    sent = stack.send(_ALICE, stack.chat(_ALICE), "What's the capital of Peru?")
    assert json.dumps("omni-quick-answers")[1:-1] in sent
    assert json.dumps(TRACK_OVERRIDE)[1:-1] in sent
    for phrase in _TRAILER_PHRASES:
        assert phrase not in sent, phrase
