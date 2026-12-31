"""Journeys: a small job asked in an agent's chat is done in the foreground.

A person who asks an agent for a tiny script with tests wants the work and one reply
saying what was done. Running it as a background task leaves the chat with a stray
"Meanwhile I'll ..." line and a later wake that means nothing to them.

The ask includes a slow setup step, a virtualenv with pytest installed, since that's what
tempts a background run, and it's asked in a few fresh chats, since the slip is occasional.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, assistant_text

_ASK = (
    "Make a tiny Python CLI project that converts Celsius to Fahrenheit, in a new folder "
    "named {folder} with its own virtualenv and pytest installed in it, plus a couple of "
    "pytest tests. Run the tests in that virtualenv. Keep it small."
)
#: Tools that do the work, so a chat that only replied doesn't pass.
_WORK_TOOLS = ("Bash", "Write", "Edit")
#: Fresh chats the ask is made in; each must stay in the foreground.
_CHATS = 3

#: Narration of work left running behind the reply.
_MEANWHILE = re.compile(
    r"\bmeanwhile\b|\bI'll (?:report|let you know|tell you) (?:back )?(?:when|once) it finishes\b",
    re.IGNORECASE,
)

#: How long each chat is watched after its reply, for a background task's late wake: long
#: enough for a slow install left running behind it.
_LATE_WAKE_WINDOW_S = 180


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
    chats: list[tuple[str, float]] = []
    for attempt in range(_CHATS):
        chat = agent.chat(OWNER)
        turn = agent.send(OWNER, chat, _ASK.format(folder=f"c2f_{attempt}"))
        print(f"[journey] chat {attempt} turn {turn.status}: {turn.text}", flush=True)
        assert turn.status == "idle", turn.status
        assert turn.text.strip(), f"the agent never replied in chat {attempt}"
        chats.append((chat, time.monotonic()))

    for attempt, (chat, replied) in enumerate(chats):
        # A background task wakes the chat again when it finishes; give each chat the time
        # to, from its own reply.
        time.sleep(max(0.0, replied + _LATE_WAKE_WINDOW_S - time.monotonic()))
        snapshot = agent.client(OWNER).get(f"/v1/sessions/{chat}")
        snapshot.raise_for_status()
        items = list(snapshot.json().get("items", []))
        calls = agent.tool_calls(OWNER, chat)
        print(f"[journey] chat {attempt} calls: {[str(c.get('name')) for c in calls]}", flush=True)

        names = [str(call.get("name")) for call in calls]
        assert any(tool in name for name in names for tool in _WORK_TOOLS), (
            f"chat {attempt} never did the work: {names}"
        )
        backgrounded = [str(call.get("name")) for call in calls if _backgrounded(call)]
        assert not backgrounded, f"chat {attempt} ran in the background: {backgrounded}"
        narration = [match.group(0) for match in _MEANWHILE.finditer(assistant_text(items))]
        assert not narration, f"chat {attempt} narrated background work: {narration}"
        assert not _background_wakes(items), f"a background task woke chat {attempt}"


def test_a_stored_background_wake_counts_as_one() -> None:
    """The wake as the app stores it in the chat, so the journey's check can see it."""
    wake = {
        "type": "message",
        "status": "completed",
        "role": "user",
        "content": [
            {
                "type": "input_text",
                "text": "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n"
                '<summary>Background command "Install pytest" completed (exit code 0)</summary>\n'
                "</task-notification>",
            }
        ],
        "is_meta": True,
    }
    asked = {
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "Make a tiny CLI."}],
    }
    reply = {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "Background task completed"}],
    }
    assert _background_wakes([asked, wake, reply]) == 1
