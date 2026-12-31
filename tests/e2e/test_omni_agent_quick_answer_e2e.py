"""E2E: a created agent's chat is told to end a quick answer with the answer, not a tracking line.

A real server and runner, Claude Code in tmux and the mock LLM behind it (the stack the
learning e2e builds). A chat on a created agent runs a quick question, and the request
Claude Code sends the model names the quick-answers skill and carries no closing line
about tracking. The "track this" override stays in the same request, so a person can still
ask for a task. A late helper wake after a quick answer is stored once, beside the one answer.
Loading the quick-answers skill hands the model the rules for a wake-up the person never
saw and for a question sent while work runs.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_agent_quick_answer_e2e.py -v
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from omnigent.omni_agents.guidance import TRACK_OVERRIDE
from tests.e2e.test_omni_agent_learning_e2e import (  # noqa: F401
    _ALICE,
    _Stack,
    load_skill,
    pytestmark,
    stack,
)

#: Closing lines a quick answer used to end with. None may reach the model.
_TRAILER_PHRASES = ("Happy to help!", "Nothing to keep track of")

#: The text a helper's completion wakes the chat with; the web hides it in an agent chat.
_PEER_WAKE_TEXT = "[System: Message from another session]"
_WAKE_TIMEOUT_S = 30.0
_SETTLE_S = 5.0


def _items(client: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    response = client.get(
        f"/v1/sessions/{session_id}/items", params={"order": "asc", "limit": 1000}
    )
    response.raise_for_status()
    return list(response.json()["data"])


def _assistant_texts(items: list[dict[str, Any]]) -> list[str]:
    return [
        json.dumps(item.get("content"))
        for item in items
        if item.get("type") == "message" and item.get("role") == "assistant"
    ]


def test_a_quick_answer_chat_is_sent_without_a_tracking_trailer(stack: _Stack) -> None:  # noqa: F811
    sent = stack.send(_ALICE, stack.chat(_ALICE), "What's the capital of Peru?")
    assert json.dumps("omni-quick-answers")[1:-1] in sent
    assert json.dumps(TRACK_OVERRIDE)[1:-1] in sent
    for phrase in _TRAILER_PHRASES:
        assert phrase not in sent, phrase


def test_a_late_helper_wake_is_stored_once_beside_the_one_answer(stack: _Stack) -> None:  # noqa: F811
    """The quick answer is stored once; a helper's late completion adds no second one.

    What this proves: after the quick question's answer is stored, a helper's completion,
    sent as the peer-wake marker a native chat receives, is stored once as a person-less
    system item, and the chat keeps exactly that one assistant answer, unchanged. It does not
    prove what a real model would write back: the mock answers with scripted text, so the
    reply to the marker is not checked, only what the server keeps.
    """
    chat = stack.chat(_ALICE)
    stack.send(_ALICE, chat, "What's the capital of Peru?", responses=[{"text": "Lima."}])
    client = stack.clients[_ALICE]
    answers = _assistant_texts(_items(client, chat))
    assert len(answers) == 1, answers

    client.post(
        f"/v1/sessions/{chat}/events",
        json={
            "type": "external_conversation_item",
            "data": {
                "source_id": "helper-complete-1",
                "item_type": "message",
                "item_data": {
                    "role": "user",
                    "content": [{"type": "input_text", "text": _PEER_WAKE_TEXT}],
                },
                "response_id": None,
            },
        },
    ).raise_for_status()

    deadline = time.monotonic() + _WAKE_TIMEOUT_S
    wakes: list[dict[str, Any]] = []
    while time.monotonic() < deadline and not wakes:
        items = _items(client, chat)
        wakes = [i for i in items if _PEER_WAKE_TEXT in json.dumps(i.get("content"))]
        time.sleep(0.5)
    assert len(wakes) == 1, wakes
    assert wakes[0].get("role") == "user"
    # Let any reply the wake would cause settle before counting answers.
    time.sleep(_SETTLE_S)
    items = _items(client, chat)
    assert len([i for i in items if _PEER_WAKE_TEXT in json.dumps(i.get("content"))]) == 1
    assert _assistant_texts(items) == answers


def test_the_loaded_skill_answers_a_mid_job_question_and_keeps_wakes_unmentioned(
    stack: _Stack,  # noqa: F811
) -> None:
    """What Claude Code sends the model once the chat loads the quick-answers skill.

    What this proves: the loaded skill reaches the model with both rules, a direct answer
    for a message sent while work runs and no mention of a hidden wake-up. It does not prove
    a real model follows them: the mock's replies are scripted.
    """
    sent = load_skill(stack, stack.chat(_ALICE), "omni-quick-answers")
    assert "gets its own direct answer first" in sent
    assert "Never mention the notice, a wake-up or a wait step" in sent
