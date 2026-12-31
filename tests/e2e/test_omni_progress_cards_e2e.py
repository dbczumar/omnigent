"""E2E: a task the chat recorded shows its progress there as cards.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then drives
it over HTTP. The person's chat records a task, which posts its New card at once. The
Back office splits it into two sub-tasks. When the first finishes, the server's task
watcher wakes the chat, and the agent posts one progress card the server fills in. The
second asks the person a question, which always posts a Waiting card; the person's reply
turns it Answered. When the last finishes, the task closes and its Done card is the chat's
outcome line.
"""

from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Callable
from typing import Any

import httpx

from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.progress_cards import progress_wake_id
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

_MERGED = (
    "The export is at 0% (merged at 11:43 AM). New exports stop using the old queue over "
    "the next hour, and exports already running there finish as they are. The merged change "
    "and the export dashboard show it."
)
_CHECKED = (
    "New exports skip the old queue: the last hour's exports all ran on the new one. The "
    "export dashboard shows no new jobs on the old queue, and nothing else changed for the "
    "people using it."
)
_CARD_TYPES = ("omni.task.progress_update", "omni.task.outcome_notice")


def _items(db_uri: str, chat: str) -> list[Any]:
    return SqlAlchemyConversationStore(db_uri).list_items(chat, limit=200).data


def _cards(db_uri: str, chat: str) -> list[dict[str, Any]]:
    cards = []
    for item in _items(db_uri, chat):
        if item.type != "resource_event" or item.data.event_type not in _CARD_TYPES:
            continue
        resource = item.data.resource or {}
        if "card" in resource:
            cards.append({"event_type": item.data.event_type, **resource})
    return cards


def _wake(db_uri: str, chat: str, task: str, finished: str) -> str | None:
    """The server's note to the chat that *finished*, a part of *task*, finished.

    The chat's host is away, so the note waits in the chat as its next turn.
    """
    item = SqlAlchemyConversationStore(db_uri).get_item(chat, progress_wake_id(task, [finished]))
    if item is None or getattr(item.data, "origin", None) != FAILURE_WATCH_ORIGIN:
        return None
    return "".join(
        part.get("text", "") if isinstance(part, dict) else getattr(part, "text", "")
        for part in item.data.content
    )


async def _once(
    read: Callable[[], Any], settled: Callable[[Any], bool], timeout_s: float = 30
) -> Any:
    """*read*'s value once *settled* holds for it, or as it is after *timeout_s* seconds."""
    deadline = asyncio.get_running_loop().time() + timeout_s
    value = await _read(read)
    while not settled(value) and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)
        value = await _read(read)
    return value


async def _read(read: Callable[[], Any]) -> Any:
    value = read()
    return await value if inspect.isawaitable(value) else value


async def test_a_new_task_and_each_completion_post_their_cards_in_the_chat(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    board = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _session(db_uri, board, ALICE)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
    # A person's chat has a host; while it's away, a turn for the chat waits there for it.
    SqlAlchemyConversationStore(db_uri).set_host_id(chat_id, uuid.uuid4().hex, "/work/chat")

    failed, receipt = await _call(
        client, chat, "omni_task_record", title="Turn off the export ramp"
    )
    assert not failed, receipt
    assert receipt["reply"].endswith("I'll check in every 15 minutes with what's new.")
    # Nothing is planned yet: the New card waits for the plan, so it's posted once.
    assert _cards(db_uri, chat_id) == []

    office = _session(db_uri, board, ALICE, role=True)
    steps = []
    for title in ("Merge the ramp to 0%", "Check new exports skip the old queue"):
        failed, step = await _call(client, office, "ticket_create", title=title)
        assert not failed, step
        placed = await client.put(
            f"/v1/projects/{board}/tickets/{receipt['id']}/children",
            headers=HEADERS,
            json={"child_ticket_id": step["id"]},
        )
        assert placed.status_code == 200, placed.text
        steps.append(step["id"])
    # The New card follows the plan until a part finishes: "0 of 2", listing both.
    cards = await _once(
        lambda: _cards(db_uri, chat_id),
        lambda cards: bool(cards) and cards[-1]["card"]["total"] == 2,
    )
    planned = cards[-1]["card"]
    assert planned["state"] == "new", cards
    assert planned["ticket_id"] == receipt["id"]
    assert all(card["card"]["total"] > 0 for card in cards), cards
    assert (planned["done"], planned["total"]) == (0, 2)
    assert planned["planned"] == ["Merge the ramp to 0%", "Check new exports skip the old queue"]

    # The first part finishes: the server wakes the chat to say so.
    failed, done = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=steps[0],
        stage_id="done",
        comment=_MERGED,
        final=True,
    )
    assert not failed, done
    wake = await _once(lambda: _wake(db_uri, chat_id, receipt["id"], steps[0]), bool)
    assert wake is not None
    assert wake.startswith("[System: Part of a task finished]\n"), wake
    assert "Finished: Merge the ramp to 0%" in wake
    assert "omni_task_progress" in wake

    # It's news, so the agent posts one card, which the server fills in.
    failed, posted = await _call(
        client,
        chat,
        "omni_task_progress",
        task=f"T-{receipt['number']}",
        take="The ramp is off.",
    )
    assert not failed, posted
    progress = _cards(db_uri, chat_id)[-1]["card"]
    assert progress["state"] == "progress"
    assert (progress["done"], progress["total"]) == (1, 2)
    assert progress["finished"] == ["Merge the ramp to 0%"]
    assert progress["next"] == "Check new exports skip the old queue"
    assert progress["take"] == "The ramp is off."

    # The second part asks the person: its Waiting card posts with no judgment call.
    failed, asked = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=steps[1],
        add_labels=[{"key": "needs-human", "value": "Which queue?"}],
        comment=f"@{ALICE} Which queue should the check watch?",
    )
    assert not failed, asked
    cards = await _once(
        lambda: _cards(db_uri, chat_id), lambda cards: cards[-1]["card"]["state"] == "waiting"
    )
    waiting = cards[-1]["card"]
    assert waiting["state"] == "waiting", cards
    assert waiting["ask"]["ticket_id"] == steps[1]
    assert waiting["ask"]["title"] == "Check new exports skip the old queue"
    assert "Which queue should the check watch?" in (waiting["ask"]["question"] or "")
    # The person replies on the asking ticket, as the card's Reply does: it turns Answered.
    replied = await client.post(
        f"/v1/projects/{board}/tickets/{steps[1]}/comments",
        headers=HEADERS,
        json={"text": "The old one"},
    )
    assert replied.status_code in (200, 201), replied.text
    cards = await _once(
        lambda: _cards(db_uri, chat_id), lambda cards: cards[-1]["card"]["state"] == "answered"
    )
    answered = cards[-1]["card"]
    assert answered["state"] == "answered", cards
    assert answered["ask"]["key"] == waiting["ask"]["key"]
    assert answered["ask"]["answer"] == "The old one"
    states = [card["card"]["state"] for card in cards]
    assert [state for state in states if state != "new"] == ["progress", "waiting", "answered"]
    assert set(states[: states.index("progress")]) == {"new"}

    # The last part finishes the task; its Done card is the chat's outcome line.
    failed, done = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=steps[1],
        stage_id="done",
        comment=_CHECKED,
        final=True,
    )
    assert not failed, done
    cards = await _once(
        lambda: _cards(db_uri, chat_id), lambda cards: cards[-1]["card"]["state"] == "done"
    )
    last = cards[-1]
    assert last["card"]["state"] == "done", cards
    assert last["event_type"] == "omni.task.outcome_notice"
    assert (last["card"]["done"], last["card"]["total"]) == (2, 2)
    assert last["card"]["finished"] == ["Check new exports skip the old queue"]


_FINISHED_RUN = ("succeeded", "failed", "skipped")


def _check_in_states(db_uri: str, board: str, task: str) -> list[dict[str, Any]]:
    """The check-in states recorded on *task*, oldest first: one per message the chat has."""
    page = SqlAlchemyProjectTicketStore(db_uri).list_events(board, task, limit=200)
    return [
        event.payload["omni_check_in"]
        for event in page.items
        if isinstance(event.payload, dict) and "omni_check_in" in event.payload
    ]


async def _runs(client: httpx.AsyncClient, check_in: str) -> list[dict[str, Any]]:
    """The check-in's runs, newest first, as its history route reports them."""
    response = await client.get(
        f"/v1/scheduled-tasks/{check_in}/runs", headers=HEADERS, params={"limit": 50}
    )
    assert response.status_code == 200, response.text
    return response.json()["runs"]


async def test_a_check_in_posts_what_is_new_once_and_then_only_when_something_is(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards the check-in end to end: a fire after a part finished records what's new once;
    a fire with nothing new since then records nothing and is skipped."""
    client, db_uri = factory_server
    board = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _session(db_uri, board, ALICE)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyConversationStore(db_uri).set_host_id(chat_id, uuid.uuid4().hex, "/work/chat")

    failed, receipt = await _call(
        client, chat, "omni_task_record", title="Turn off the export ramp"
    )
    assert not failed, receipt
    check_in = receipt["check_in"]["id"]
    office = _session(db_uri, board, ALICE, role=True)
    steps = []
    for title in ("Merge the ramp to 0%", "Check new exports skip the old queue"):
        failed, step = await _call(client, office, "ticket_create", title=title)
        assert not failed, step
        placed = await client.put(
            f"/v1/projects/{board}/tickets/{receipt['id']}/children",
            headers=HEADERS,
            json={"child_ticket_id": step["id"]},
        )
        assert placed.status_code == 200, placed.text
        steps.append(step["id"])
    # Only the first part finishes: the task stays open, so its check-in stays on.
    failed, done = await _call(
        client,
        office,
        "ticket_update",
        ticket_id=steps[0],
        stage_id="done",
        comment=_MERGED,
        final=True,
    )
    assert not failed, done

    # The schedule fires now, as its 15-minute rule would: the chat hears what's new once.
    fired = await client.post(f"/v1/scheduled-tasks/{check_in}/run", headers=HEADERS)
    assert fired.status_code == 202, fired.text
    first = await _once(
        lambda: _runs(client, check_in),
        lambda runs: bool(runs) and runs[0]["status"] in _FINISHED_RUN,
        timeout_s=240,
    )
    assert first and first[0]["status"] == "succeeded", first[0].get("error_code")
    # The check-in's state is recorded once the chat has its message: the finished part only.
    states = _check_in_states(db_uri, board, receipt["id"])
    assert len(states) == 1, states
    assert states[0]["done"] == [steps[0]], states

    # Nothing new since: the next fire is skipped and the chat hears nothing more.
    fired = await client.post(f"/v1/scheduled-tasks/{check_in}/run", headers=HEADERS)
    assert fired.status_code == 202, fired.text
    second = await _once(
        lambda: _runs(client, check_in),
        lambda runs: len(runs) >= 2 and runs[0]["status"] in _FINISHED_RUN,
        timeout_s=240,
    )
    assert (second[0]["status"], second[0].get("error_code")) == ("skipped", "nothing_new"), second
    assert _check_in_states(db_uri, board, receipt["id"]) == states
