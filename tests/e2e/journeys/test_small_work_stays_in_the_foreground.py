"""Journeys: a small job asked in an agent's chat is done in the foreground.

A person who asks an agent for a tiny script with tests wants the work and one reply
saying what was done. Running it as a background task leaves the chat with a stray
"Meanwhile I'll ..." line and a later wake that means nothing to them.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, assistant_text

_ASK = (
    "Write a tiny Python CLI that converts Celsius to Fahrenheit, with a couple of pytest "
    "tests, and run the tests. Keep it small."
)

#: Narration of work left running behind the reply.
_MEANWHILE = re.compile(
    r"\bmeanwhile\b|\bwhile (?:that|this|it) runs\b|"
    r"\bI'll (?:report|let you know) (?:back )?(?:when|once) it finishes\b",
    re.IGNORECASE,
)

#: How long to keep watching after the reply, for a background task's late wake.
_LATE_WAKE_WINDOW_S = 60


def _backgrounded(call: dict[str, Any]) -> bool:
    """Whether a tool call started work that keeps running after it returns."""
    arguments = call.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return "run_in_background" in arguments
    return isinstance(arguments, dict) and bool(arguments.get("run_in_background"))


#: A finished background task's wake, as the harness sends it into the chat.
_BACKGROUND_WAKE = re.compile(r"<task-notification>|\bBackground task completed\b", re.IGNORECASE)


def _background_wakes(items: list[dict[str, Any]]) -> int:
    """How many user-role messages are a background task waking the chat."""
    count = 0
    for item in items:
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        if item.get("type") != "message" or data.get("role") != "user":
            continue
        text = " ".join(
            str(block.get("text", ""))
            for block in data.get("content") or []
            if isinstance(block, dict)
        )
        count += bool(_BACKGROUND_WAKE.search(text))
    return count


def test_a_tiny_cli_with_tests_is_done_in_the_foreground(agent: AgentStack) -> None:
    chat = agent.chat(OWNER)
    turn = agent.send(OWNER, chat, _ASK)
    print(f"[journey] turn {turn.status}: {turn.text}", flush=True)
    assert turn.status == "idle", turn.status
    assert turn.text.strip(), "the agent never replied"

    # A background task wakes the chat again when it finishes; give it the time to.
    time.sleep(_LATE_WAKE_WINDOW_S)
    snapshot = agent.client(OWNER).get(f"/v1/sessions/{chat}")
    snapshot.raise_for_status()
    items = list(snapshot.json().get("items", []))
    calls = agent.tool_calls(OWNER, chat)
    print(f"[journey] calls: {[str(call.get('name')) for call in calls]}", flush=True)

    backgrounded = [str(call.get("name")) for call in calls if _backgrounded(call)]
    assert not backgrounded, f"the small job ran as background work: {backgrounded}"
    narration = [match.group(0) for match in _MEANWHILE.finditer(assistant_text(items))]
    assert not narration, f"the chat narrated work running behind the reply: {narration}"
    assert not _background_wakes(items), "a background task woke the chat after the reply"
