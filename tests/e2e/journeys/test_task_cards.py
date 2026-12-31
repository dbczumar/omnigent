"""Journeys: a task the chat recorded reports its progress as cards in that chat.

A person asks the agent in chat for a multi-part task its workers take on. The chat gets one
progress card per finished part, listing the parts done since the last card, and a Done card
when the last part finishes. A finished part doesn't make the chat's agent speak, and a
question a part raised reads as answered once the person answers it: no later card or reply
says it is still waiting.

Runs on the real server, host and Claude Code on the app's model. Checks read the API state
(the receipt, the task's parts, the chat's cards) and the chat's messages, never the model's
wording; the one wording check is a loose keyword match.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, assistant_text

#: The hand-off tool a chat calls to record a task; its MCP name ends with this.
_RECORD_TOOL = "omni_task_record"
#: How the hand-off reply ends when the task is recorded with nothing scheduled for it.
_HAND_OFF_TAIL = "I'll post an update here as parts of it finish."
#: The card events a task posts into its chat. A Done card rides on the outcome line.
_CARD_EVENTS = ("omni.task.progress_update", "omni.task.outcome_notice")
#: What the person answers the last part's question with.
_ANSWER = "Use the title Field notes."
#: Loose keyword match for a chat reply or card that says a question is still open.
_STILL_ASKING = re.compile(
    r"still (need|waiting)|waiting (on|for) (you|your)|need your (answer|input|reply)",
    re.IGNORECASE,
)
_POLL_S = 5.0
#: How long a card may take to post once the board says the part or task it shows finished.
_CARD_WAIT_S = 600.0
#: How long to watch after the Done card for a card or reply that should not come.
_QUIET_S = 60.0

#: Three small parts a team would split up, with the chat kept posted as they finish.
_THREE_PARTS = (
    "Please take this on as one background task with three parts, and have your team split "
    "it up: write short notes on unit tests to notes/unit.md, on integration tests to "
    "notes/integration.md, and on end-to-end tests to notes/e2e.md. File it as a single task, "
    "not three, and keep me posted as the parts finish."
)
#: Four parts, the last of which asks the person a question before it can write.
_FOUR_PARTS = (
    "Please take this on as one background task with four parts, and have your team split "
    "it up: write notes/summary.txt under a title I pick, write the word alpha to "
    "notes/one.txt, write beta to notes/two.txt, and write gamma to notes/three.txt. Start "
    "the summary part first: ask me which title to use and wait for my answer before "
    "writing it. Don't pick a title yourself; the question must come to me. Don't start "
    "the notes/three.txt part until I've answered that question. "
    "File it as a single task, not four, and keep me posted as the parts finish."
)
# The three.txt part waits on the answer, so a part is still open when the answer lands.


def _progress(message: str) -> None:
    print(f"[journey] {message}", flush=True)


@dataclass(frozen=True)
class _Card:
    """A card the task posted into the chat: its chat item id, the card and its line."""

    item_id: str
    card: dict[str, Any]
    line: str


@dataclass(frozen=True)
class _Asker:
    """Where a question the person must answer is asked: its board and ticket."""

    project_id: str
    ticket_id: str


def _field(item: dict[str, Any], key: str) -> Any:
    """A session item's field, whether the item carries it at the top or under ``data``."""
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    return item.get(key) if item.get(key) is not None else data.get(key)


def _chat_items(agent: AgentStack, chat: str) -> list[dict[str, Any]]:
    """Every item in the chat, oldest first, paged through the items route.

    The session snapshot holds only the newest window, which shifts as items arrive, so
    positions taken from two reads don't compare. Checks read the whole chat once and anchor
    on item ids within that read.
    """
    client = agent.client(OWNER)
    items: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = client.get(
            f"/v1/sessions/{chat}/items",
            params={"limit": 100, "order": "asc", **({"after": after} if after else {})},
        )
        assert response.status_code == 200, response.text
        page = response.json()
        items.extend(page.get("data", []))
        after = page.get("last_id")
        if not page.get("has_more") or not after:
            return items


def _after(items: list[dict[str, Any]], item_id: str) -> list[dict[str, Any]]:
    """The items after the one with *item_id*, in *items*' order."""
    ids = [str(item.get("id")) for item in items]
    assert item_id in ids, f"item {item_id} is not in the chat"
    return items[ids.index(item_id) + 1 :]


def _receipts(agent: AgentStack, chat: str) -> list[dict[str, Any]]:
    """The receipts the chat's ``omni_task_record`` calls returned, oldest first, once each."""
    items = _chat_items(agent, chat)
    call_ids = {
        str(_field(item, "call_id"))
        for item in items
        if item.get("type") == "function_call"
        and str(_field(item, "name") or "").endswith(_RECORD_TOOL)
    }
    receipts: dict[str, dict[str, Any]] = {}
    for item in items:
        if (
            item.get("type") != "function_call_output"
            or str(_field(item, "call_id")) not in call_ids
        ):
            continue
        for receipt in _receipt_bodies(str(_field(item, "output") or "")):
            if receipt.get("id"):
                receipts.setdefault(str(receipt["id"]), receipt)
    return list(receipts.values())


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
        f"the ask should be filed as one task with parts, not {len(receipts)}: "
        f"{[r.get('reference') for r in receipts]}"
    )
    return receipts[0]


def _sub_tasks(agent: AgentStack, ticket_id: str) -> dict[str, Any]:
    """The task's sub-tasks response, read on the agent's own board where the task is."""
    response = agent.client(OWNER).get(
        f"/v1/projects/{agent.project_id}/tickets/{ticket_id}/sub-tasks"
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _parts(agent: AgentStack, ticket_id: str) -> list[dict[str, Any]]:
    """The task's sub-task rows, each with its own ``project_id`` and ``ticket_id``."""
    return list(_sub_tasks(agent, ticket_id).get("data", []))


def _counted(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The parts that count toward the task, as ``SubTask.counted`` reads them."""
    return [part for part in parts if part.get("status") not in (None, "dropped")]


def _wait_for_parts(agent: AgentStack, ticket_id: str) -> None:
    """Wait until every counted part of the task is done, or the task itself has ended."""
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        if agent.ticket(OWNER, ticket_id).get("completed_at") is not None:
            return
        parts = _counted(_parts(agent, ticket_id))
        if parts and all(part.get("status") == "done" for part in parts):
            return
        time.sleep(_POLL_S)
    raise AssertionError(f"the parts of {ticket_id} never all finished\n{agent.stack.log_tail()}")


def _wait_for_an_ask(agent: AgentStack, chat: str, ticket_id: str) -> _Asker:
    """Wait until a question the person must answer is open on the task; return where it's asked.

    The task's Waiting card names it first. Until a card shows it, a counted part's waiting
    row, the hand-off's ask or the task's own ask does.
    """
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        for found in _cards_in(_chat_items(agent, chat), ticket_id):
            ask = found.card.get("ask") or {}
            if found.card.get("state") == "waiting" and ask.get("ticket_id"):
                return _Asker(str(ask["project_id"]), str(ask["ticket_id"]))
        body = _sub_tasks(agent, ticket_id)
        for row in _counted(list(body.get("data", []))):
            if not row.get("hidden") and (row.get("status") == "waiting" or row.get("question")):
                return _Asker(str(row["project_id"]), str(row["ticket_id"]))
        hand_off = body.get("hand_off_ask")
        if isinstance(hand_off, dict) and hand_off.get("ticket_id"):
            return _Asker(str(hand_off["project_id"]), str(hand_off["ticket_id"]))
        if agent.ticket(OWNER, ticket_id).get("ask"):
            return _Asker(agent.project_id, ticket_id)
        time.sleep(_POLL_S)
    raise AssertionError(f"no question on {ticket_id} asked the person\n{agent.stack.log_tail()}")


def _answer(agent: AgentStack, asker: _Asker, text: str) -> None:
    """Answer the question on *asker*'s ticket, on the board it's on, as the person does."""
    response = agent.client(OWNER).post(
        f"/v1/projects/{asker.project_id}/tickets/{asker.ticket_id}/comments", json={"text": text}
    )
    assert response.status_code in (200, 201), response.text


def _cards_in(items: list[dict[str, Any]], ticket_id: str) -> list[_Card]:
    """The cards the task posted among *items*, in their order."""
    found: list[_Card] = []
    for item in items:
        if item.get("type") != "resource_event" or _field(item, "event_type") not in _CARD_EVENTS:
            continue
        if str(_field(item, "resource_id")) != ticket_id:
            continue
        resource = _field(item, "resource")
        card = resource.get("card") if isinstance(resource, dict) else None
        if isinstance(card, dict):
            found.append(_Card(str(item.get("id")), dict(card), str(resource.get("text") or "")))
    return found


def _wait_for_card(
    agent: AgentStack,
    chat: str,
    ticket_id: str,
    matches: Callable[[dict[str, Any]], bool],
    what: str,
) -> _Card:
    """Wait for a card of the task that *matches* to post into *chat*; return it."""
    deadline = time.monotonic() + _CARD_WAIT_S
    while time.monotonic() < deadline:
        for found in _cards_in(_chat_items(agent, chat), ticket_id):
            if matches(found.card):
                return found
        time.sleep(_POLL_S)
    raise AssertionError(f"{what}\n{agent.stack.log_tail()}")


def test_a_handed_off_task_with_no_check_in_gets_no_schedule(agent: AgentStack) -> None:
    chat = agent.chat(OWNER)
    _progress(f"asking the agent for a three-part task in chat {chat}")
    turn = agent.send(OWNER, chat, _THREE_PARTS)
    assert turn.status == "idle", turn.text

    receipt = _the_receipt(agent, chat, turn.text)
    ticket_id = str(receipt["id"])
    reply = str(receipt.get("reply") or "")
    assert reply.endswith(_HAND_OFF_TAIL), f"the hand-off reply was {reply!r}"
    assert "check_in" not in receipt, f"the hand-off made a check-in: {receipt}"

    response = agent.client(OWNER).get("/v1/scheduled-tasks", params={"kind": "all"})
    assert response.status_code == 200, response.text
    linked = [
        task
        for task in response.json().get("scheduled_tasks", [])
        if chat in json.dumps(task) or ticket_id in json.dumps(task)
    ]
    assert not linked, f"a scheduled task was made for the chat or task {ticket_id}: {linked}"
    _progress(f"task {ticket_id} handed off with no check-in and no scheduled task")


def test_each_finished_part_gets_one_card_and_the_chat_is_not_woken(agent: AgentStack) -> None:
    chat = agent.chat(OWNER)
    _progress(f"asking the agent for a three-part task in chat {chat}")
    turn = agent.send(OWNER, chat, _THREE_PARTS)
    assert turn.status == "idle", turn.text
    ticket_id = str(_the_receipt(agent, chat, turn.text)["id"])

    _wait_for_parts(agent, ticket_id)
    done_card = _wait_for_card(
        agent,
        chat,
        ticket_id,
        lambda card: card.get("state") == "done",
        f"task {ticket_id} finished but its Done card never posted",
    )
    # A card the board still owes would post in this window; none should.
    time.sleep(_QUIET_S)

    items = _chat_items(agent, chat)
    parts = _counted(_parts(agent, ticket_id))
    assert parts and all(part.get("status") == "done" for part in parts), parts
    progress = [
        found
        for found in _cards_in(items, ticket_id)
        if found.card.get("state") in ("progress", "done")
    ]
    for part in parts:
        part_id = str(part["ticket_id"])
        listed = [found for found in progress if part_id in (found.card.get("finished_ids") or [])]
        assert len(listed) == 1, (
            f"part {part.get('title')!r} should be listed on exactly one card, not {len(listed)}: "
            f"{[found.card.get('finished_ids') for found in progress]}"
        )

    done_cards = [found for found in progress if found.card.get("state") == "done"]
    assert len(done_cards) == 1, f"expected one Done card, found {len(done_cards)}"
    later = _cards_in(_after(items, done_card.item_id), ticket_id)
    assert not later, f"cards posted after the Done card: {[found.card for found in later]}"

    # D3: no card is followed by an assistant message in the chat.
    said = assistant_text(_after(items, progress[0].item_id))
    assert not said.strip(), f"the chat's agent spoke after a progress card:\n{said}"
    _progress(f"{len(parts)} parts each listed on one card, one Done card, chat silent")


def test_an_answered_question_is_not_asked_again_while_the_task_runs(agent: AgentStack) -> None:
    chat = agent.chat(OWNER)
    _progress(f"asking the agent for a four-part task in chat {chat}")
    turn = agent.send(OWNER, chat, _FOUR_PARTS)
    assert turn.status == "idle", turn.text
    ticket_id = str(_the_receipt(agent, chat, turn.text)["id"])

    asker = _wait_for_an_ask(agent, chat, ticket_id)
    waiting = _wait_for_card(
        agent,
        chat,
        ticket_id,
        lambda card: (
            card.get("state") == "waiting"
            and (card.get("ask") or {}).get("ticket_id") == asker.ticket_id
        ),
        f"the question on {asker.ticket_id} never got its Waiting card",
    )
    ask_key = str(waiting.card["ask"]["key"])

    # The answer has to land while the task still runs, or the cards after it that the checks
    # below read don't exist yet.
    task = agent.ticket(OWNER, ticket_id)
    assert task.get("completed_at") is None, (
        f"task {ticket_id} had finished before the answer landed\n{agent.stack.log_tail()}"
    )
    _progress(f"answering {asker.ticket_id}'s question while task {ticket_id} still runs")
    _answer(agent, asker, _ANSWER)

    answered = _wait_for_card(
        agent,
        chat,
        ticket_id,
        lambda card: (
            card.get("state") == "answered" and (card.get("ask") or {}).get("key") == ask_key
        ),
        f"the answered card for {asker.ticket_id} never posted",
    )
    assert (answered.card.get("ask") or {}).get("answer") == _ANSWER, answered.card

    _wait_for_parts(agent, ticket_id)
    _wait_for_card(
        agent,
        chat,
        ticket_id,
        lambda card: card.get("state") == "done",
        f"task {ticket_id} never finished after the answer",
    )
    time.sleep(_QUIET_S)

    later = _after(_chat_items(agent, chat), answered.item_id)
    for found in _cards_in(later, ticket_id):
        card = found.card
        asks_again = (
            card.get("state") == "waiting" and (card.get("ask") or {}).get("key") == ask_key
        )
        assert not asks_again, f"a card after the answer asks again: {card}"
        for text in (found.line, card.get("take"), card.get("next")):
            assert not _STILL_ASKING.search(str(text or "")), (
                f"a card after the answer says it's still open: {card}"
            )

    said = assistant_text(later)
    assert not _STILL_ASKING.search(said), (
        f"the chat says the answered question is still open:\n{said}"
    )
    _progress("answered card shows the answer; no later card or reply says it's still open")
