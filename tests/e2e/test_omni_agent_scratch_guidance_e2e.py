"""E2E: a created agent's Claude Code chat is told to keep scratch files local and steps plain.

A real server and runner, Claude Code in tmux and the mock LLM behind it (the stack the
learning e2e builds). A chat on a created agent runs a turn, and the request Claude Code
sends the model lists the omni-work-habits skill, and loading it sends the scratch-files
section: screenshots under the working folder,
overwritten rather than deleted, and one plain command per step, so Auto's own safety
check has no compound delete to stop.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_scratch_guidance_e2e.py -v
"""

from __future__ import annotations

import json
import re

from omnigent.omni_agents.guidance import ROLE_OMNI_GUIDANCE, SCRATCH_FILES_GUIDANCE
from omnigent.omni_agents.system_skills import system_skill
from tests.e2e.test_omni_agent_learning_e2e import (  # noqa: F401
    _ALICE,
    _Stack,
    load_skill,
    pytestmark,
    stack,
)


def test_a_created_agents_chat_gets_the_scratch_files_guidance(stack: _Stack) -> None:  # noqa: F811
    chat = stack.chat(_ALICE)
    sent = stack.send(_ALICE, chat, "Screenshot the settings page at three widths.")
    # The request lists the skill that carries the section, with its description.
    skill = system_skill("omni-work-habits")
    assert skill is not None
    assert json.dumps(f"{skill.name}: {skill.description}")[1:-1] in sent
    # Loading it sends the section, as the board's workers get it in their role text.
    assert SCRATCH_FILES_GUIDANCE in ROLE_OMNI_GUIDANCE
    loaded = load_skill(stack, chat, skill.name)
    for line in re.sub(r"(?m)^### ", "## ", SCRATCH_FILES_GUIDANCE).splitlines():
        # The request is JSON, so the line is compared as JSON text.
        assert json.dumps(line)[1:-1] in loaded, line
