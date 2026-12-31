"""Journeys: a task handed to a specialist agent reports back in the chat that asked for it.

A person asks their agent to have a specialist agent do a short piece of work. The chat gets
one Done card for the task, naming the specialist that did it, and nothing else for that task:
no second outcome line, no message relayed from the specialist after the card, and no reply
from the chat after the card. The cards and lines name the person's own task, never the number
the specialist filed on its own board.

Runs on the real server, host and Claude Code on the app's model. Checks read the API state
(the receipt, the task, the chat's items) and the chat's messages, never the model's wording.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, assistant_text, pin_app_model

#: The hand-off tool a chat calls to record a task; its MCP name ends with this.
_RECORD_TOOL = "omni_task_record"
#: The card events a task posts into its chat. A Done card rides on the outcome line.
_CARD_EVENTS = ("omni.task.progress_update", "omni.task.outcome_notice")
_OUTCOME_EVENT = "omni.task.outcome_notice"
#: How a message relayed from another agent's session begins.
_PEER_PREFIX = "[Message from session"
#: The name the specialist agent is created with, and the chat is told to use.
_SPECIALIST_NAME = "Notes writer"
_REQUEST = (
    f"Please have {_SPECIALIST_NAME} write a short note to notes/hello.md, one line that says "
    "hello. File it as a single task, and keep me posted as it finishes."
)
_POLL_S = 5.0
#: How long a card may take to post once the board says the task finished.
_CARD_WAIT_S = 600.0
#: How long to watch after the Done card for a card, relayed message or reply that should not come.
_QUIET_S = 60.0

pytestmark = [
    pytest.mark.live,
    pytest.mark.posix_only,
    pytest.mark.skip(reason="Needs an approved real-model route for journeys (pending)"),
]


def _progress(message: str) -> None:
    print(f"[journey] {message}", flush=True)


def _field(item: dict[str, Any], key: str) -> Any:
    """A session item's field, whether the item carries it at the top or under ``data``."""
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    return item.get(key) if item.get(key) is not None else data.get(key)


def _chat_items(agent: AgentStack, chat: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/sessions/{chat}")
    assert response.status_code == 200, response.text
    return list(response.json().get("items", []))


def _user_text(item: dict[str, Any]) -> str:
    data = item.get("data") if isinstance(item.get("data"), dict) else item
    if item.get("type") != "message" or data.get("role") != "user":
        return ""
    return "\n".join(
        str(block.get("text") or "")
        for block in data.get("content") or []
        if isinstance(block, dict)
    )


def _receipts(agent: AgentStack, chat: str) -> list[dict[str, Any]]:
    """The receipts the chat's ``omni_task_record`` calls returned, oldest first."""
    items = _chat_items(agent, chat)
    call_ids = {
        str(_field(item, "call_id"))
        for item in items
        if item.get("type") == "function_call"
        and str(_field(item, "name") or "").endswith(_RECORD_TOOL)
    }
    receipts = []
    for item in items:
        if (
            item.get("type") != "function_call_output"
            or str(_field(item, "call_id")) not in call_ids
        ):
            continue
        receipts.extend(_receipt_bodies(str(_field(item, "output") or "")))
    return receipts


def _receipt_bodies(output: str) -> list[dict[str, Any]]:
    """The receipt dicts in a tool output.

    An MCP tool's output is stored as the JSON of its content blocks
    (``[{"type": "text", "text": "{...}"}]``); a native tool's is the receipt itself.
    """
    try:
        body = json.loads(output)
    except json.JSONDecodeError:
        return []
    if isinstance(body, dict):
        return [body]
    found: list[dict[str, Any]] = []
    for block in body if isinstance(body, list) else []:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        try:
            inner = json.loads(str(block.get("text") or ""))
        except json.JSONDecodeError:
            continue
        if isinstance(inner, dict):
            found.append(inner)
    return found


def _the_receipt(agent: AgentStack, chat: str, turn_text: str) -> dict[str, Any]:
    """The one task the chat's hand-off recorded."""
    receipts = _receipts(agent, chat)
    assert receipts, f"the hand-off recorded no task:\n{turn_text}\n{agent.stack.log_tail()}"
    assert len(receipts) == 1, (
        f"the ask should be filed as one task, not {len(receipts)}: "
        f"{[r.get('reference') for r in receipts]}"
    )
    return receipts[0]


def _cards(items: list[dict[str, Any]], ticket_id: str) -> list[tuple[int, str, dict, str]]:
    """The card events *ticket_id* posted into the chat, oldest first.

    Each is ``(position, event_type, card, line)``: its position among the chat's items, the
    event, the card the server filled in (empty for a plain line), and the line the chat shows.
    """
    found: list[tuple[int, str, dict, str]] = []
    for index, item in enumerate(items):
        if item.get("type") != "resource_event" or _field(item, "event_type") not in _CARD_EVENTS:
            continue
        if str(_field(item, "resource_id")) != ticket_id:
            continue
        resource = _field(item, "resource")
        resource = resource if isinstance(resource, dict) else {}
        card = resource.get("card") if isinstance(resource.get("card"), dict) else {}
        found.append(
            (index, str(_field(item, "event_type")), dict(card), str(resource.get("text") or ""))
        )
    return found


def _wait_for_done_card(agent: AgentStack, chat: str, ticket_id: str) -> int:
    """Wait for the Done card of *ticket_id* to post into *chat*; return its position."""
    deadline = time.monotonic() + _CARD_WAIT_S
    while time.monotonic() < deadline:
        for index, event, card, _ in _cards(_chat_items(agent, chat), ticket_id):
            if event == _OUTCOME_EVENT and card.get("state") == "done":
                return index
        time.sleep(_POLL_S)
    raise AssertionError(
        f"task {ticket_id} finished but its Done card never posted\n{agent.stack.log_tail()}"
    )


def _specialist(agent: AgentStack) -> tuple[str, str]:
    """A second agent made the way the harness makes the first: its id and its board's id."""
    client = agent.client(OWNER)
    created = client.post("/v1/omni-agents", json={"name": _SPECIALIST_NAME})
    assert created.status_code == 200, created.text
    specialist = str(created.json()["id"])
    activated = client.post(f"/v1/omni-agents/{specialist}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(client, specialist, agent.gateway)
    return specialist, str(created.json()["project_id"])


def _board_numbers(agent: AgentStack, project_id: str) -> set[int]:
    """The task numbers on a board, as its tickets show them."""
    response = agent.client(OWNER).get(f"/v1/projects/{project_id}/tickets")
    assert response.status_code == 200, response.text
    rows = response.json().get("data", [])
    return {int(row["number"]) for row in rows if row.get("number") is not None}


def _task_ref(number: int) -> re.Pattern[str]:
    """The task number as a card or outcome line shows it, matched as a whole token."""
    return re.compile(rf"\bT-{number}\b")


def test_a_hand_off_gets_one_done_card_naming_the_specialist(agent: AgentStack) -> None:
    specialist, specialist_project = _specialist(agent)
    chat = agent.chat(OWNER)
    _progress(f"asking the agent to hand a note to {_SPECIALIST_NAME} in chat {chat}")
    turn = agent.send(OWNER, chat, _REQUEST)
    assert turn.status == "idle", turn.text

    ticket_id = str(_the_receipt(agent, chat, turn.text)["id"])
    agent.wait_done(OWNER, ticket_id)
    done_index = _wait_for_done_card(agent, chat, ticket_id)
    # A card the board still owes would post in this window; none should.
    time.sleep(_QUIET_S)
    items = _chat_items(agent, chat)
    cards = _cards(items, ticket_id)
    outcomes = [card for card in cards if card[1] == _OUTCOME_EVENT]

    # 1. One Done card for the requester's task, and it names the specialist as the doer.
    done = [card for card in outcomes if card[2].get("state") == "done"]
    assert len(done) == 1, f"expected one Done card, found {len(done)}: {outcomes}"
    doer = str(done[0][2].get("doer") or "")
    assert _SPECIALIST_NAME in doer or specialist in doer, f"the Done card's doer was {doer!r}"

    # 2. No plain outcome line without a card, and no second outcome at all.
    plain = [line for _, _, card, line in outcomes if not card]
    assert not plain, f"outcome lines posted without a card: {plain}"
    assert len(outcomes) == 1, f"the task posted {len(outcomes)} outcome items: {outcomes}"

    # 3. No message relayed from the specialist arrives after the Done card.
    relayed = [
        index
        for index, item in enumerate(items)
        if index > done_index and _user_text(item).startswith(_PEER_PREFIX)
    ]
    assert not relayed, f"relayed messages arrived after the Done card: item positions {relayed}"

    # 4. The chat's agent says nothing after the Done card.
    said = assistant_text(items[done_index + 1 :])
    assert not said.strip(), f"the chat's agent spoke after the Done card:\n{said}"

    # 5. The card and outcome texts name only the requester's task number.
    requester = int(agent.ticket(OWNER, ticket_id)["number"])
    texts = "\n".join(line for _, _, _, line in cards)
    assert _task_ref(requester).search(texts), f"the requester's task number is missing: {texts!r}"
    for number in _board_numbers(agent, specialist_project) - {requester}:
        assert not _task_ref(number).search(texts), (
            f"a specialist board's task number {number} appears in the chat's cards: {texts!r}"
        )
    _progress(f"task {ticket_id} has one Done card naming {doer!r}; chat silent after it")


@pytest.mark.xfail(reason="New card for hand-offs lands with the follow-up change", strict=False)
def test_a_hand_off_posts_a_new_card_below_the_reply(agent: AgentStack) -> None:
    _specialist(agent)
    chat = agent.chat(OWNER)
    turn = agent.send(OWNER, chat, _REQUEST)
    assert turn.status == "idle", turn.text

    ticket_id = str(_the_receipt(agent, chat, turn.text)["id"])
    items = _chat_items(agent, chat)
    news = [index for index, _, card, _ in _cards(items, ticket_id) if card.get("state") == "new"]
    assert news, f"the hand-off posted no New card for {ticket_id}"

    # The card sits below the reply that announces the hand-off, not above it.
    replies = [index for index, item in enumerate(items) if assistant_text([item]).strip()]
    assert replies and news[0] > replies[-1], (
        f"the New card at {news[0]} is not below the reply at {replies[-1:]}"
    )
