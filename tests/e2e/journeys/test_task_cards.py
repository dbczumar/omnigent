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


def _field(item: dict[str, Any], key: str) -> Any:
    """A session item's field, whether the item carries it at the top or under ``data``."""
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    return item.get(key) if item.get(key) is not None else data.get(key)


def _chat_items(agent: AgentStack, chat: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/sessions/{chat}")
    assert response.status_code == 200, response.text
    return list(response.json().get("items", []))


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
        f"the ask should be filed as one task with parts, not {len(receipts)}: "
        f"{[r.get('reference') for r in receipts]}"
    )
    return receipts[0]


def _parts(agent: AgentStack, ticket_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(
        f"/v1/projects/{agent.project_id}/tickets/{ticket_id}/sub-tasks"
    )
    assert response.status_code == 200, response.text
    return list(response.json().get("data", []))


def _wait_for_parts(agent: AgentStack, ticket_id: str) -> None:
    """Wait until every part of the task is done, or the task itself has ended."""
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        if agent.ticket(OWNER, ticket_id).get("completed_at") is not None:
            return
        parts = _parts(agent, ticket_id)
        if parts and all(part.get("status") == "done" for part in parts):
            return
        time.sleep(_POLL_S)
    raise AssertionError(f"the parts of {ticket_id} never all finished\n{agent.stack.log_tail()}")


def _wait_for_an_ask(agent: AgentStack, ticket_id: str) -> str:
    """Wait for a part of the task to ask the person a question; return that part's id."""
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        for row in _parts(agent, ticket_id):
            part = str(row["ticket_id"])
            if agent.ticket(OWNER, part).get("ask"):
                return part
        time.sleep(_POLL_S)
    raise AssertionError(f"no part of {ticket_id} asked the person\n{agent.stack.log_tail()}")


def _task_cards(
    agent: AgentStack, chat: str, ticket_id: str
) -> list[tuple[int, dict[str, Any], str]]:
    """The cards the task posted into *chat*, oldest first.

    Each is ``(position, card, line)``: its position among the chat's items, the card the
    server filled in, and the line the chat shows for it.
    """
    found: list[tuple[int, dict[str, Any], str]] = []
    for index, item in enumerate(_chat_items(agent, chat)):
        if item.get("type") != "resource_event" or _field(item, "event_type") not in _CARD_EVENTS:
            continue
        if str(_field(item, "resource_id")) != ticket_id:
            continue
        resource = _field(item, "resource")
        card = resource.get("card") if isinstance(resource, dict) else None
        if isinstance(card, dict):
            found.append((index, dict(card), str(resource.get("text") or "")))
    return found


def _wait_for_card(
    agent: AgentStack,
    chat: str,
    ticket_id: str,
    matches: Callable[[dict[str, Any]], bool],
    what: str,
) -> tuple[int, dict[str, Any], str]:
    """Wait for a card of the task that *matches* to post into *chat*; return it."""
    deadline = time.monotonic() + _CARD_WAIT_S
    while time.monotonic() < deadline:
        for found in _task_cards(agent, chat, ticket_id):
            if matches(found[1]):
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
    done_index, _, _ = _wait_for_card(
        agent,
        chat,
        ticket_id,
        lambda card: card.get("state") == "done",
        f"task {ticket_id} finished but its Done card never posted",
    )
    # A card the board still owes would post in this window; none should.
    time.sleep(_QUIET_S)

    parts = _parts(agent, ticket_id)
    assert parts and all(part.get("status") == "done" for part in parts), parts
    cards = _task_cards(agent, chat, ticket_id)
    progress = [
        (index, card) for index, card, _ in cards if card.get("state") in ("progress", "done")
    ]
    for part in parts:
        title = str(agent.ticket(OWNER, str(part["ticket_id"])).get("title") or "")
        listed = [card for _, card in progress if title in card.get("finished", [])]
        assert len(listed) == 1, (
            f"part {title!r} should be listed on exactly one card, not {len(listed)}: "
            f"{[card.get('finished') for _, card in progress]}"
        )

    done_cards = [index for index, card in progress if card.get("state") == "done"]
    assert len(done_cards) == 1, f"expected one Done card, found {len(done_cards)}"
    later = [index for index, _, _ in cards if index > done_index]
    assert not later, f"cards posted after the Done card: item positions {later}"

    # D3: no card is followed by an assistant message in the chat.
    first_card = progress[0][0]
    said = assistant_text(_chat_items(agent, chat)[first_card:])
    assert not said.strip(), f"the chat's agent spoke after a progress card:\n{said}"
    _progress(f"{len(parts)} parts each listed on one card, one Done card, chat silent")


def test_an_answered_question_is_not_asked_again_while_the_task_runs(agent: AgentStack) -> None:
    chat = agent.chat(OWNER)
    _progress(f"asking the agent for a four-part task in chat {chat}")
    turn = agent.send(OWNER, chat, _FOUR_PARTS)
    assert turn.status == "idle", turn.text
    ticket_id = str(_the_receipt(agent, chat, turn.text)["id"])

    asker = _wait_for_an_ask(agent, ticket_id)
    _, waiting, _ = _wait_for_card(
        agent,
        chat,
        ticket_id,
        lambda card: (
            card.get("state") == "waiting" and (card.get("ask") or {}).get("ticket_id") == asker
        ),
        f"the question from part {asker} never got its Waiting card",
    )
    ask_key = str(waiting["ask"]["key"])

    # The answer has to land while another part is still running, or the cards after it that
    # the checks below read don't exist yet.
    running = [
        part
        for part in _parts(agent, ticket_id)
        if str(part["ticket_id"]) != asker and part.get("status") != "done"
    ]
    assert running, (
        f"every other part of {ticket_id} finished before the question was raised, so the "
        f"answer didn't land mid-task\n{agent.stack.log_tail()}"
    )
    _progress(f"answering part {asker}'s question while {len(running)} part(s) still run")
    agent.comment(OWNER, asker, _ANSWER)

    answered_index, answered, _ = _wait_for_card(
        agent,
        chat,
        ticket_id,
        lambda card: (
            card.get("state") == "answered" and (card.get("ask") or {}).get("key") == ask_key
        ),
        f"the answered card for part {asker} never posted",
    )
    assert (answered.get("ask") or {}).get("answer") == _ANSWER, answered

    _wait_for_card(
        agent,
        chat,
        ticket_id,
        lambda card: card.get("state") == "done",
        f"task {ticket_id} never finished after the answer",
    )
    time.sleep(_QUIET_S)

    for index, card, line in _task_cards(agent, chat, ticket_id):
        if index <= answered_index:
            continue
        asks_again = (
            card.get("state") == "waiting" and (card.get("ask") or {}).get("key") == ask_key
        )
        assert not asks_again, f"a card after the answer asks again: {card}"
        assert not _STILL_ASKING.search(line), (
            f"a card after the answer says it's still open: {line}"
        )

    said = assistant_text(_chat_items(agent, chat)[answered_index:])
    assert not _STILL_ASKING.search(said), (
        f"the chat says the answered question is still open:\n{said}"
    )
    _progress("answered card shows the answer; no later card or reply says it's still open")
