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
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, _items, assistant_text

#: What the background command prints when it ends. The person's message holds only the
#: shell arithmetic, so the value shows up only in the command's own output.
_DONE_COMMAND = "echo journeys-mid-job-done-$((3600 + 4131))"
_DONE = "journeys-mid-job-done-7731"
#: How long the background command runs, and how long to wait past it for a last reply.
_JOB_S = 240
_AFTER_JOB_S = 180.0
_POLL_S = 5.0
_VERSION = re.compile(r"python\s*3\.\d+", re.IGNORECASE)
_MACHINERY = re.compile(
    r"\bnotices?\b|\bnotification|\bwak(?:e|es|ing|e-up)\b|\bwoke\b|wait(?:ing)? step"
    r"|system reminder|task.notification",
    re.IGNORECASE,
)


def _is_output(item: dict[str, Any]) -> bool:
    """Whether *item* carries the command's output: a tool result or a hidden notice.

    Nothing else counts: not the person's messages, the agent's text or reasoning, nor the
    calls it makes, so the agent writing the value out never counts as the command ending.
    """
    if item.get("type") == "function_call_output":
        return True
    data = item.get("data") if isinstance(item.get("data"), dict) else item
    return (
        item.get("type") == "message"
        and data.get("role") == "user"
        and bool(data.get("is_meta") or data.get("origin"))
    )


def _job_ended(agent: AgentStack, session_id: str) -> bool:
    return any(
        _DONE in json.dumps(item)
        for item in _items(agent.client(OWNER), session_id)
        if _is_output(item)
    )


def test_a_mid_job_question_is_answered_and_the_wake_up_is_not_mentioned(
    agent: AgentStack,
) -> None:
    chat = agent.chat(OWNER)
    started = agent.send(
        OWNER,
        chat,
        f"Run `sleep {_JOB_S} && {_DONE_COMMAND}` as a background command, so it doesn't "
        "hold up our chat, and tell me when it's finished.",
    )
    assert started.status == "idle", started.text
    assert not _job_ended(agent, chat), "the job finished before the question was asked"

    answer = agent.send(OWNER, chat, "Quick one: which Python version does python3 report here?")
    assert answer.status == "idle", answer.text
    assert _VERSION.search(answer.text), answer.text
    assert not _job_ended(agent, chat), "the job finished before the answer, so not mid-job"

    # Whatever the chat writes once the job ends, as the person would read it.
    client = agent.client(OWNER)
    before = len(_items(client, chat))
    deadline = time.monotonic() + _JOB_S + _AFTER_JOB_S
    while time.monotonic() < deadline:
        snapshot = client.get(f"/v1/sessions/{chat}", params={"include_items": "false"})
        snapshot.raise_for_status()
        settled = snapshot.json().get("status") == "idle"
        if settled and _job_ended(agent, chat) and assistant_text(_items(client, chat)[before:]):
            break
        time.sleep(_POLL_S)
    assert _job_ended(agent, chat), "the background command never finished"
    late_text = assistant_text(_items(client, chat)[before:])
    named = [m.group(0) for m in _MACHINERY.finditer(late_text)]
    assert not named, (named, late_text)
