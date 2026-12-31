"""A task handed to another agent ends in the requester's chat like one it recorded itself.

When that agent finishes, the chat gets one Done card naming it. The completion adds no
separate line and starts no turn, and the only task number shown is the requester's own. The
hand-off's guidance asks the agent for no reply of its own when it's done.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, TASK_TOOL_NAME
from omnigent.omni_agents.hand_off_link import link_by_reference, sync_from_event
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_REF_LABEL,
    HAND_OFF_THREAD_LABEL,
    hand_off_item_id,
)
from omnigent.omni_agents.progress_cards import PROGRESS_CARD_EVENT_TYPE
from omnigent.omni_agents.task_briefs import TaskBriefs
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE, post_outcome
from omnigent.omni_agents.tools import OmniTaskTools, hand_off_ask
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_failure_watch import _first_stage, _say
from tests.server.test_omni_progress_cards import _Delivery, _finish

pytestmark = pytest.mark.asyncio

_TITLE = "Write a short note on the release"
_REFINISHED = (
    "The release note is written again with a rollback section added, so the people using the "
    "export know how to undo the change. It is saved in this agent's workspace at "
    "notes/release.md, and it links the merged changes and the dashboard for the new numbers."
)
_FINAL = (
    "The release note is written and saved in this agent's workspace at notes/release.md. "
    "It covers the three changes that shipped this week and what each one means for the "
    "people using the export. The note links the merged changes and the dashboard that "
    "shows the new numbers, so anyone can check it."
)


@dataclass
class _Scene:
    chat_id: str
    task_board_id: str
    task_id: str
    task_number: int
    filed_number: int
    #: The requester chat's resource events about the task, oldest first, as their resource.
    shown: list[dict[str, Any]]
    #: The chat's message items after the hand-off, before the agent finished.
    messages_at_finish: list[str]
    #: The chat's message items at the end.
    messages_at_end: list[str]
    board_id: str
    receiver_id: str
    office: dict[str, str]


def _items_of(db_uri: str, chat_id: str) -> list[Any]:
    return SqlAlchemyConversationStore(db_uri).list_items(chat_id, limit=200, order="asc").data


def _task_items(db_uri: str, chat_id: str, ticket_id: str) -> list[dict[str, Any]]:
    found = []
    for item in _items_of(db_uri, chat_id):
        data = item.data
        if getattr(data, "resource_id", None) != ticket_id or item.type != "resource_event":
            continue
        if data.event_type not in (PROGRESS_CARD_EVENT_TYPE, TASK_OUTCOME_EVENT_TYPE):
            continue
        resource = data.resource if isinstance(data.resource, dict) else {}
        found.append({"event_type": data.event_type, **resource})
    return found


def _message_ids(db_uri: str, chat_id: str) -> list[str]:
    return [item.id for item in _items_of(db_uri, chat_id) if item.type == "message"]


async def _completed_hand_off(
    client: Any,
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> _Scene:
    """A person's chat hands a task to Writers, which files it and finishes it.

    The request reaches Writers' thread as a live host takes it, and the filed task is labeled
    as the back office labels one filed in a thread, then linked by its reference as the server
    links it at filing. The board's notifier feeds each of the agent's ticket events to the
    chat, as it does.
    """

    async def send(
        self: Any, _conversation: Any, _project: Any, ticket: dict[str, Any], *rest: Any
    ) -> None:
        handed = rest[2]
        thread = self._factory.session_conversation(handed["session_id"])
        _say(
            SqlAlchemyConversationStore(db_uri),
            thread.id,
            "user",
            stable_id=hand_off_item_id(str(ticket["id"]), thread.id),
        )
        return

    monkeypatch.setattr(OmniTaskTools, "_send_hand_off", send)
    omni_id = await _omni_with_team(client, db_uri)
    chat = _session(db_uri, omni_id, ALICE)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
    factory = client._transport.app.state.factory
    failed, made = await _call(
        client, chat, AGENT_CREATE_TOOL_NAME, name="Writers", description="Writes notes"
    )
    assert not failed, made

    failed, handed = await _call(client, chat, TASK_TOOL_NAME, title=_TITLE, handed_to=made["id"])
    assert not failed, handed
    sender = factory.tickets.get_ticket(omni_id, handed["id"])
    assert sender is not None
    thread_id = next(
        label["value"] for label in sender.labels if label["key"] == HAND_OFF_THREAD_LABEL
    )
    # An earlier task on the specialist's board, so the filed task's number differs from the
    # requester's and the number check can tell them apart.
    SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        made["id"],
        title="Earlier work",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, made["id"]),
    )
    receiver = SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        made["id"],
        title=_TITLE,
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, made["id"]),
        labels=[
            {"key": ASKED_BY_LABEL, "value": chat_id},
            {"key": HAND_OFF_CHAT_LABEL, "value": thread_id},
            {"key": HAND_OFF_REF_LABEL, "value": f"{omni_id}:{sender.id}"},
        ],
    )
    link_by_reference(factory, receiver)
    # Writers' acknowledgement into the chat names its own task, as the hand-off asks.
    SqlAlchemyConversationStore(db_uri).append(
        chat_id,
        [
            NewConversationItem(
                response_id="ack",
                type="message",
                data=MessageData(
                    role="user",
                    content=[
                        {
                            "type": "input_text",
                            "text": (f"[Message from session {thread_id}] T-{receiver.number}"),
                        }
                    ],
                ),
            )
        ],
    )
    messages_before = _message_ids(db_uri, chat_id)
    office = _session(db_uri, made["id"], ALICE, role=True)
    await _finish(client, office, receiver.id, _FINAL)
    messages_at_finish = _message_ids(db_uri, chat_id)

    board = factory.project(made["id"], refresh_gate=False)
    for event in factory.tickets.list_events(made["id"], receiver.id, limit=100).items:
        post_outcome(factory, board, event)
        sync_from_event(factory, board, event)

    return _Scene(
        chat_id=chat_id,
        task_board_id=omni_id,
        task_id=handed["id"],
        task_number=handed["number"],
        filed_number=receiver.number,
        shown=_task_items(db_uri, chat_id, handed["id"]),
        messages_at_finish=[m for m in messages_at_finish if m not in messages_before],
        messages_at_end=[m for m in _message_ids(db_uri, chat_id) if m not in messages_before],
        board_id=made["id"],
        receiver_id=receiver.id,
        office=office,
    )


async def test_a_hand_off_completion_shows_one_done_card_naming_the_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        scene = await _completed_hand_off(client, db_uri, monkeypatch)
        done = [item for item in scene.shown if item.get("card", {}).get("state") == "done"]
        assert len(done) == 1, scene.shown
        assert done[0]["card"].get("doer") == "Writers", done[0]["card"]
        # It says what was delivered, not only that it's done.
        assert "release note" in done[0]["card"].get("take", ""), done[0]["card"]
        # The Done card is the task's only line: no plain "is done" notice beside it.
        outcomes = [item for item in scene.shown if item["event_type"] == TASK_OUTCOME_EVENT_TYPE]
        assert all("card" in item for item in outcomes), outcomes
    finally:
        for stop in unregister:
            stop()


async def test_the_requesters_task_reads_closed_with_the_result_when_read_by_id(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chat's task a hand-off closed reads as done, with its completion date and the
    agent's result, from the ticket read; the board's listing carries no completion date."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        scene = await _completed_hand_off(client, db_uri, monkeypatch)
        tickets = f"/v1/projects/{scene.task_board_id}/tickets"
        read = await client.get(f"{tickets}/{scene.task_id}", headers=HEADERS)
        assert read.status_code == 200, read.text
        task = read.json()
        assert task["completed_at"] is not None, task
        assert str(task["latest_update"]).startswith("Writers finished it:"), task
        assert "release note" in task["latest_update"], task
        listed = await client.get(tickets, headers=HEADERS, params={"limit": 100})
        assert listed.status_code == 200, listed.text
        row = next(row for row in listed.json()["data"] if row["id"] == scene.task_id)
        assert row["stage_id"] == task["stage_id"]
        assert row.get("completed_at") is None, row
    finally:
        for stop in unregister:
            stop()


async def test_only_the_requesters_task_number_is_shown(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        scene = await _completed_hand_off(client, db_uri, monkeypatch)
        texts = [str(item.get("text", "")) for item in scene.shown]
        assert all(f"T-{scene.filed_number}" not in text for text in texts), texts
        assert all(f"T-{scene.task_number}" in text for text in texts if text), texts
    finally:
        for stop in unregister:
            stop()


async def test_a_hand_off_completion_starts_no_turn_in_the_requesters_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        scene = await _completed_hand_off(client, db_uri, monkeypatch)
        assert scene.messages_at_end == scene.messages_at_finish == [], scene.messages_at_end
    finally:
        for stop in unregister:
            stop()


async def test_a_hand_off_finished_again_after_a_reopen_reaches_the_requesters_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The task is reopened after its first finish and finishes again: the chat that asked
    gets a second Done card with the new result, and its agent is woken once to hear it."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        scene = await _completed_hand_off(client, db_uri, monkeypatch)
        factory = client._transport.app.state.factory
        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery)  # type: ignore[arg-type]
        await briefs.heard(scene.board_id, scene.receiver_id)
        assert delivery.sent == [], delivery.sent

        failed, moved = await _call(
            client,
            scene.office,
            "ticket_update",
            ticket_id=scene.receiver_id,
            stage_id=_first_stage(db_uri, scene.board_id),
        )
        assert not failed, moved
        await _finish(client, scene.office, scene.receiver_id, _REFINISHED)
        board = factory.project(scene.board_id, refresh_gate=False)
        for event in factory.tickets.list_events(
            scene.board_id, scene.receiver_id, limit=100
        ).items:
            post_outcome(factory, board, event)
            sync_from_event(factory, board, event)
        await briefs.heard(scene.board_id, scene.receiver_id)
        await briefs.heard(scene.board_id, scene.receiver_id)

        done = [
            item
            for item in _task_items(db_uri, scene.chat_id, scene.task_id)
            if item.get("card", {}).get("state") == "done"
        ]
        assert len(done) == 2, done
        assert "rollback" in done[-1]["card"].get("take", ""), done[-1]
        assert [session for session, _ in delivery.sent] == [scene.chat_id], delivery.sent
        assert "rollback" in delivery.sent[0][1].text, delivery.sent[0][1].text
    finally:
        for stop in unregister:
            stop()


async def test_a_ticket_copying_a_hand_offs_labels_gets_no_done_line(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second top-level ticket with the receiver's reference and asker labels is not the
    chat's hand-off: the requester's chat gets no Done line for it."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        scene = await _completed_hand_off(client, db_uri, monkeypatch)
        factory = client._transport.app.state.factory
        receiver = factory.tickets.get_ticket(scene.board_id, scene.receiver_id)
        assert receiver is not None
        copy = SqlAlchemyProjectTicketStore(db_uri).create_ticket(
            scene.board_id,
            title="Copied note",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, scene.board_id),
            labels=[dict(label) for label in receiver.labels],
        )
        await _finish(client, scene.office, copy.id, _FINAL)
        board = factory.project(scene.board_id, refresh_gate=False)
        for event in factory.tickets.list_events(scene.board_id, copy.id, limit=100).items:
            post_outcome(factory, board, event)
            sync_from_event(factory, board, event)

        done = [
            item
            for item in _task_items(db_uri, scene.chat_id, scene.task_id)
            if item.get("card", {}).get("state") == "done"
        ]
        assert len(done) == 1, done
        assert all(f"T-{copy.number}" not in str(item.get("text", "")) for item in done), done
    finally:
        for stop in unregister:
            stop()


async def test_a_hand_off_asks_for_no_reply_when_its_done() -> None:
    # A reply when it's done is relayed into the requester's chat beside its Done card.
    ask = hand_off_ask(7)
    assert "done or waiting" not in ask, ask
    assert "when it's done" in ask and "only when" in ask, ask
