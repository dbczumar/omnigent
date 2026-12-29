"""A chat's hand-off ticket follows the ticket its receiving agent filed for it.

The receiver is linked from its acknowledgement, then its stage, ask and completion are copied
onto the chat's ticket: on the receiver's event path, and on the failure watch's pass as the
fallback. The Tasks list reads the link for the task's number and its start.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL, NEEDS_HUMAN_LABEL, WAITING_LABEL
from omnigent.factory.ticket_store import (
    EventActor,
    SqlAlchemyProjectTicketStore,
    Ticket,
    TicketRef,
)
from omnigent.omni_agents.failure_watch import STUCK_LABEL, FailureWatch
from omnigent.omni_agents.hand_off_link import HAND_OFF_TASK_LABEL, sync_from_event
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_STALL_SECONDS,
    HAND_OFF_THREAD_LABEL,
    hand_off_item_id,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _agent_project
from tests.server.test_omni_failure_watch import _first_stage, _RecordingDelivery, _say


async def _boards(client: Any, db_uri: str) -> tuple[str, str]:
    """Omni's board and a Builder agent's board, both activated."""
    omni_id = _agent_project(db_uri)
    builder_id = _agent_project(db_uri, name="Builder", builtin=None)
    for project_id in (omni_id, builder_id):
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
    return omni_id, builder_id


def _stages(db_uri: str, project_id: str) -> Any:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    return project_stages(factory_settings(project.config))


def _acknowledge(
    conversations: SqlAlchemyConversationStore,
    chat_id: str,
    thread_id: str,
    sender_number: int,
    receiver_number: int,
) -> None:
    conversations.append(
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
                            "text": f"[Message from session {thread_id}]\nGot your "
                            f"T-{sender_number}: filed as T-{receiver_number}.",
                        }
                    ],
                ),
            )
        ],
    )


def _record(
    db_uri: str, omni_id: str, chat_id: str, thread_id: str, builder_id: str, title: str
) -> Ticket:
    """Omni's chat recorded a task for Builder's thread, and the request reached the thread."""
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    sender = tickets.create_ticket(
        omni_id,
        title=title,
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, omni_id),
        labels=[
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": WAITING_LABEL, "value": "on Builder, which does it"},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat_id},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread_id},
        ],
    )
    _say(conversations, thread_id, "user", stable_id=hand_off_item_id(sender.id, thread_id))
    return sender


def _hand_off(
    db_uri: str, omni_id: str, builder_id: str, *, filler: bool = True, twin: bool = False
) -> SimpleNamespace:
    """Omni's chat handed a task to Builder, which filed it and acknowledged with its number.

    *filler* files another Builder ticket first, so the two boards' numbers differ; without it
    both are the first on their boards. *twin* records the same request a second time before
    Builder files it, as a re-sent hand-off does.
    """
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    sender = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Ship the fixes")
    again = (
        _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Ship the fixes")
        if twin
        else None
    )
    if filler:
        tickets.create_ticket(
            builder_id,
            title="Earlier work",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, builder_id),
            labels=[],
        )
    receiver = tickets.create_ticket(
        builder_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, builder_id),
        labels=[{"key": ASKED_BY_LABEL, "value": chat.id}],
    )
    _acknowledge(conversations, chat.id, thread.id, sender.number, receiver.number)
    if again is not None:
        _acknowledge(conversations, chat.id, thread.id, again.number, receiver.number)
    return SimpleNamespace(chat=chat, thread=thread, sender=sender, receiver=receiver, twin=again)


def _watch(factory: Any, db_uri: str, now: float) -> FailureWatch:
    return FailureWatch(
        factory, SqlAlchemyConversationStore(db_uri), _RecordingDelivery(), clock=lambda: now
    )


def _labels(db_uri: str, project_id: str, ticket_id: str) -> dict[str, str]:
    stored = SqlAlchemyProjectTicketStore(db_uri).get_ticket(project_id, ticket_id)
    assert stored is not None
    return {label["key"]: label.get("value") or "" for label in stored.labels}


def _lines(db_uri: str, project_id: str, ticket_id: str) -> list[str]:
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    events = tickets.list_events(project_id, ticket_id, limit=100).items
    return [str(event.payload["text"]) for event in events if "text" in event.payload]


def _receiver_moved(factory: Any, db_uri: str, builder_id: str, ticket_id: str) -> None:
    """Feed the receiver's events to the chats' tickets, as the board's notifier does."""
    board = factory.project(builder_id, refresh_gate=False)
    for event in factory.tickets.list_events(builder_id, ticket_id, limit=100).items:
        sync_from_event(factory, board, event)


@pytest.mark.asyncio
async def test_an_acknowledged_receiver_is_linked_and_the_task_reads_its_number(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    watch = _watch(factory, db_uri, hand.sender.created_at + 60)

    await watch.check_once()

    assert _labels(db_uri, omni_id, hand.sender.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{hand.receiver.id}"
    )
    with patch(
        "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 60
    ):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert row["hand_off"]["acknowledged"] is True and row["hand_off"]["started"] is True
    assert row["hand_off"]["their_task"] == f"T-{hand.receiver.number}"
    assert row["stuck"] is False


@pytest.mark.asyncio
async def test_the_receiver_starting_moves_the_chats_ticket_on_its_event_path(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    in_progress = _stages(db_uri, builder_id).stages[1].id
    tickets = SqlAlchemyProjectTicketStore(db_uri)

    # No watch pass: only the receiver's own event reaches the chat's ticket.
    tickets.update_ticket(
        builder_id, hand.receiver.id, actor=EventActor(user_id=ALICE), stage_id=in_progress
    )
    _receiver_moved(factory, db_uri, builder_id, hand.receiver.id)

    moved = SqlAlchemyProjectTicketStore(db_uri).get_ticket(omni_id, hand.sender.id)
    assert moved is not None
    assert moved.stage_id == _stages(db_uri, omni_id).stages[1].id
    labels = _labels(db_uri, omni_id, hand.sender.id)
    assert WAITING_LABEL not in labels
    assert _lines(db_uri, omni_id, hand.sender.id) == [
        f"Builder started it as its T-{hand.receiver.number}."
    ]


@pytest.mark.asyncio
async def test_a_receiver_quiet_itself_with_active_children_is_not_flagged_on_the_chats_ticket(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    # The chat's ticket was flagged as not started before its receiver's child began.
    flagged = f"Builder hasn't started it after {HAND_OFF_STALL_SECONDS // 60} min"
    tickets.update_ticket(
        omni_id,
        hand.sender.id,
        actor=EventActor(user_id=ALICE),
        labels=[
            *hand.sender.labels,
            {"key": STUCK_LABEL, "value": flagged},
        ],
    )
    child = tickets.create_ticket(
        builder_id,
        title="Fix the parser",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_stages(db_uri, builder_id).stages[1].id,
    )
    assert tickets.place_child(
        TicketRef(builder_id, hand.receiver.id),
        TicketRef(builder_id, child.id),
        position=None,
        actor=EventActor(user_id=ALICE),
    )
    later = hand.sender.created_at + HAND_OFF_STALL_SECONDS + 240
    await _watch(factory, db_uri, later).check_once()

    assert STUCK_LABEL not in _labels(db_uri, omni_id, hand.sender.id)
    with patch("omnigent.factory.global_tasks.now_epoch", return_value=later):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert row["hand_off"]["stalled"] is False and row["stuck"] is False


@pytest.mark.asyncio
async def test_the_receiver_finishing_marks_the_chats_ticket_done(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    done = _stages(db_uri, builder_id).end_stages[0]
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    tickets.update_ticket(
        builder_id, hand.receiver.id, actor=EventActor(user_id=ALICE), stage_id=done.id
    )

    _receiver_moved(factory, db_uri, builder_id, hand.receiver.id)

    finished = SqlAlchemyProjectTicketStore(db_uri).get_ticket(omni_id, hand.sender.id)
    assert finished is not None
    assert _stages(db_uri, omni_id).get(finished.stage_id).is_complete
    assert WAITING_LABEL not in _labels(db_uri, omni_id, hand.sender.id)
    assert _lines(db_uri, omni_id, hand.sender.id)[-1] == "Builder finished it."


@pytest.mark.asyncio
async def test_an_unlinked_legacy_ticket_heals_on_one_watch_pass(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    in_progress = _stages(db_uri, builder_id).stages[1].id
    tickets.update_ticket(
        builder_id, hand.receiver.id, actor=EventActor(user_id=ALICE), stage_id=in_progress
    )
    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, hand.sender.id)

    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()

    healed = _labels(db_uri, omni_id, hand.sender.id)
    assert healed[HAND_OFF_TASK_LABEL] == f"{builder_id}:{hand.receiver.id}"
    assert WAITING_LABEL not in healed
    stored = SqlAlchemyProjectTicketStore(db_uri).get_ticket(omni_id, hand.sender.id)
    assert stored is not None
    assert stored.stage_id == _stages(db_uri, omni_id).stages[1].id


@pytest.mark.asyncio
async def test_a_receiver_on_another_board_never_links(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    other_id = _agent_project(db_uri, name="Other", builtin=None)
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    sender = tickets.create_ticket(
        omni_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, omni_id),
        labels=[
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )
    _say(conversations, thread.id, "user", stable_id=hand_off_item_id(sender.id, thread.id))
    # The chat asked the other agent's board, but the acknowledgement names that board's
    # ticket for it, and the Builder thread's board has nothing at that number.
    stray = tickets.create_ticket(
        other_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, other_id),
        labels=[{"key": ASKED_BY_LABEL, "value": chat.id}],
    )
    _acknowledge(conversations, chat.id, thread.id, sender.number, stray.number)

    await _watch(factory, db_uri, sender.created_at + 60).check_once()

    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, sender.id)


@pytest.mark.asyncio
async def test_a_receiver_filed_for_another_chat_never_links(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    other_chat = conversations.create_conversation(
        title="Another Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    # Builder's ticket for another chat takes the acknowledged number, and it's the one
    # that gets read; the chat's own receiver isn't it.
    tickets.update_ticket(
        builder_id,
        hand.receiver.id,
        actor=EventActor(user_id=ALICE),
        labels=[{"key": ASKED_BY_LABEL, "value": other_chat.id}],
    )
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()

    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, hand.sender.id)
    assert ASKED_BY_LABEL in _labels(db_uri, builder_id, hand.receiver.id)


@pytest.mark.asyncio
async def test_equal_numbers_still_link_by_the_asker_not_the_number(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id, filler=False)
    assert hand.sender.number == hand.receiver.number == 1

    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()

    assert _labels(db_uri, omni_id, hand.sender.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{hand.receiver.id}"
    )


@pytest.mark.asyncio
async def test_a_receivers_ask_is_pointed_at_not_copied_onto_the_chats_ticket(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    tickets.update_ticket(
        builder_id,
        hand.receiver.id,
        actor=EventActor(user_id=ALICE),
        labels=[
            {"key": ASKED_BY_LABEL, "value": hand.chat.id},
            {"key": NEEDS_HUMAN_LABEL, "value": ""},
        ],
    )
    _receiver_moved(factory, db_uri, builder_id, hand.receiver.id)

    labels = _labels(db_uri, omni_id, hand.sender.id)
    assert NEEDS_HUMAN_LABEL not in labels
    with patch(
        "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 60
    ):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert row["hand_off"]["asking"] == {"project_id": builder_id, "ticket_id": hand.receiver.id}

    tickets.update_ticket(
        builder_id,
        hand.receiver.id,
        actor=EventActor(user_id=ALICE),
        labels=[{"key": ASKED_BY_LABEL, "value": hand.chat.id}],
    )
    with patch(
        "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 60
    ):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert row["hand_off"]["asking"] is None


@pytest.mark.asyncio
async def test_two_records_of_one_request_show_one_row(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id, twin=True)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()

    for sender in (hand.sender, hand.twin):
        assert _labels(db_uri, omni_id, sender.id)[HAND_OFF_TASK_LABEL] == (
            f"{builder_id}:{hand.receiver.id}"
        )
    with patch(
        "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 60
    ):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    shown = [entry["id"] for entry in listed if entry["id"] in (hand.sender.id, hand.twin.id)]
    assert len(shown) == 1
