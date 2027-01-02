"""E2E: an agent's chat is told to speak before longer work and as each step starts.

A real server and runner, Claude Code in tmux and the mock LLM behind it (the stack the
learning e2e builds). Taking on a whole job sets up several automations, which can take
minutes; the request Claude Code sends the model for "automate my job" carries the rule to
say first what it'll do and a short line per step, and the standing-jobs skill, whose
setup no longer asks for a single closing line. A quick question, the nearby case, still
gets the quick-answers skill and no tracking trailer. A new agent's first chat is told to
name itself right after its opening line, and naming itself still works.

What this proves: the instructions reach the model on the real send path. It doesn't prove
what a real model writes; the mock answers with scripted text.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_says_each_step_e2e.py -v
"""

from __future__ import annotations

import json

from omnigent.omni_agents.guidance import INTRODUCE_TOOL_NAME
from tests.e2e.test_omni_agent_learning_e2e import (  # noqa: F401
    _ALICE,
    _Stack,
    pytestmark,
    stack,
)

#: The always-loaded rule, as the model receives it.
_SAY_EACH_STEP = (
    "Before your first tool call, say in one friendly line what you'll do, then a short line "
    "as each step starts or fails, not each retry."
)

#: The one-line rule the step lines replace. Neither may reach the model.
_OLD_ONE_LINE = ("Before work that takes more than a quick lookup", "say so in that line and stop")


def _in(sent: str, text: str) -> bool:
    return json.dumps(text)[1:-1] in sent


def test_taking_on_a_whole_job_is_told_to_say_each_step(stack: _Stack) -> None:  # noqa: F811
    sent = stack.send(_ALICE, stack.chat(_ALICE), "Your goal is to totally automate my job")
    assert _in(sent, _SAY_EACH_STEP)
    assert _in(sent, "omni-standing-jobs")
    for phrase in _OLD_ONE_LINE:
        assert not _in(sent, phrase), phrase


def test_a_quick_question_still_gets_a_quick_answer(stack: _Stack) -> None:  # noqa: F811
    sent = stack.send(_ALICE, stack.chat(_ALICE), "What's the capital of Peru?")
    assert _in(sent, "omni-quick-answers")
    assert _in(sent, _SAY_EACH_STEP)
    for phrase in ("Happy to help!", "Nothing to keep track of"):
        assert phrase not in sent, phrase


def test_a_new_agent_speaks_first_then_still_names_itself(stack: _Stack) -> None:  # noqa: F811
    client = stack.clients[_ALICE]
    created = client.post("/v1/omni-agents", json={})
    assert created.status_code == 200, created.text
    agent = created.json()
    assert client.post(f"/v1/omni-agents/{agent['id']}/activate").status_code == 200
    chat = stack.chat(_ALICE, str(agent["project_id"]))

    sent = stack.send(_ALICE, chat, "Keep my PRs moving")
    assert _in(sent, "You have a placeholder name. Right after your opening line, call")
    assert not _in(sent, "Before you reply, call")

    named = stack.call(
        _ALICE,
        chat,
        INTRODUCE_TOOL_NAME,
        name="PR Shepherd",
        icon="pip",
        description="Keeps your pull requests moving.",
        instructions="Nudge reviewers on stale pull requests.",
    )
    assert "PR Shepherd" in named
    after = client.get(f"/v1/omni-agents/{agent['id']}").json()
    assert after["name"] == "PR Shepherd" and after["unnamed"] is False
