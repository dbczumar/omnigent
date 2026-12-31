"""Journeys: a quick question sent while a chat runs a long job gets its own answer.

The person asks the agent for a job that runs a shell command in the background for a few
minutes and reports when it's done. While the command runs, they ask a one-line question
that needs a lookup. The reply must state the answer. When the command finishes, any reply
the agent writes must not mention a notice, a wake-up or a wait step, which the person never
saw.
"""

from __future__ import annotations

import json
import re
import time

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, _items, assistant_text

#: Printed when the background command ends; unlike anything the model could know.
_DONE = "journeys-mid-job-done-7731"
#: How long the background command runs, and how long to wait past it for a last reply.
_JOB_S = 240
_AFTER_JOB_S = 180.0
_POLL_S = 5.0
_VERSION = re.compile(r"\b3\.\d+")
_MACHINERY = re.compile(r"wake|woke|notif|background notice|wait step", re.IGNORECASE)


def _raw(agent: AgentStack, session_id: str) -> str:
    return json.dumps(_items(agent.client(OWNER), session_id))


def test_a_mid_job_question_is_answered_and_the_wake_up_is_not_mentioned(
    agent: AgentStack,
) -> None:
    chat = agent.chat(OWNER)
    started = agent.send(
        OWNER,
        chat,
        f"Run `sleep {_JOB_S} && echo {_DONE}` as a background command, so it doesn't "
        "hold up our chat, and tell me when it's finished.",
    )
    assert started.status == "idle", started.text
    assert _DONE not in _raw(agent, chat), "the job finished before the question was asked"

    answer = agent.send(OWNER, chat, "Quick one: which Python version does python3 report here?")
    assert answer.status == "idle", answer.text
    assert _VERSION.search(answer.text), answer.text
    assert _DONE not in _raw(agent, chat), "the job finished before the answer, so not mid-job"

    # Whatever the chat writes once the job ends, as the person would read it.
    client = agent.client(OWNER)
    before = len(_items(client, chat))
    deadline = time.monotonic() + _JOB_S + _AFTER_JOB_S
    while time.monotonic() < deadline:
        status = client.get(f"/v1/sessions/{chat}", params={"include_items": "false"})
        status.raise_for_status()
        settled = status.json().get("status") == "idle"
        if (
            _DONE in _raw(agent, chat)
            and settled
            and assistant_text(_items(client, chat)[before:])
        ):
            break
        time.sleep(_POLL_S)
    late_text = assistant_text(_items(client, chat)[before:])
    named = [m.group(0) for m in _MACHINERY.finditer(late_text)]
    assert not named, (named, late_text)
