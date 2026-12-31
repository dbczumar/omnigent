"""E2E: a created agent's Claude Code chat is told to attach its deliverables to their task.

A real server and runner, Claude Code in tmux and the mock LLM behind it (the stack the
learning e2e builds). A chat on a created agent runs a turn, and the request Claude Code
sends the model lists the omni-work-habits skill, and loading it sends the deliverables
section: a report, doc or screenshot the work
makes is saved under the working folder and attached to its task's ticket, so it shows
under the task's "Files it made", and scratch files stay off.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_deliverables_guidance_e2e.py -v
"""

from __future__ import annotations

import json
import re

from omnigent.omni_agents.guidance import DELIVERABLES_GUIDANCE, ROLE_OMNI_GUIDANCE
from omnigent.omni_agents.system_skills import system_skill
from tests.e2e.test_omni_agent_learning_e2e import (  # noqa: F401
    _ALICE,
    _Stack,
    load_skill,
    pytestmark,
    stack,
)


def test_a_created_agents_chat_gets_the_deliverables_guidance(stack: _Stack) -> None:  # noqa: F811
    chat = stack.chat(_ALICE)
    sent = stack.send(_ALICE, chat, "Write a one-page report on the release.")
    # The request lists the skill that carries the section, with its description.
    skill = system_skill("omni-work-habits")
    assert skill is not None
    assert json.dumps(f"{skill.name}: {skill.description}")[1:-1] in sent
    # Loading it sends the section, as the board's workers get it in their role text.
    assert DELIVERABLES_GUIDANCE in ROLE_OMNI_GUIDANCE
    loaded = load_skill(stack, chat, skill.name)
    for line in re.sub(r"(?m)^### ", "## ", DELIVERABLES_GUIDANCE).splitlines():
        # The request is JSON, so the line is compared as JSON text.
        assert json.dumps(line)[1:-1] in loaded, line
