"""A chat's hand-off ticket follows the ticket its receiving agent filed for it.

The receiver is linked from its acknowledgement, then its stage, ask and completion are copied
onto the chat's ticket: on the receiver's event path, and on the failure watch's pass as the
fallback. The Tasks list reads the link for the task's number and its start.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.stages import CANCELLED, DONE, project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL, NEEDS_HUMAN_LABEL, WAITING_LABEL
from omnigent.factory.ticket_store import (
    EventActor,
    SqlAlchemyProjectTicketStore,
    Ticket,
    TicketRef,
)
from omnigent.factory.tickets import completed_at
from omnigent.omni_agents.failure_watch import STUCK_LABEL, FailureWatch
from omnigent.omni_agents.hand_off_link import (
    HAND_OFF_TASK_LABEL,
    linked_receiver,
    sync_from_event,
)
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_STALL_SECONDS,
    HAND_OFF_THREAD_LABEL,
    hand_off_item_id,
)
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_OWNER, LEVEL_READ
from omnigent.server.omni_agents import agent_icon
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import AS_BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_sessions import _agent_project, _register
from tests.server.test_omni_failure_watch import _first_stage, _RecordingDelivery, _say
from tests.server.test_project_access_provider import BOB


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
    db_uri: str,
    omni_id: str,
    chat_id: str,
    thread_id: str,
    builder_id: str,
    title: str,
    *,
    requested_by: str | None = None,
) -> Ticket:
    """Omni's chat recorded a task for Builder's thread, and the request reached the thread."""
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    sender = tickets.create_ticket(
        omni_id,
        title=title,
        description="",
        actor=EventActor(user_id=ALICE),
        requested_by=requested_by,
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
    db_uri: str,
    omni_id: str,
    builder_id: str,
    *,
    fillers: int = 1,
    twin: bool = False,
    acknowledged: bool = True,
    requested_by: str | None = None,
) -> SimpleNamespace:
    """Omni's chat handed a task to Builder, which filed it and acknowledged with its number.

    *fillers* files that many other Builder tickets first, so the receiver's number differs
    from the chat's; the acknowledgement pairs the two numbers only when they differ. *twin*
    records the same request a second time before Builder files it, as a re-sent hand-off does.
    Without *acknowledged*, Builder files its ticket but never replies in the chat.
    """
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    sender = _record(
        db_uri,
        omni_id,
        chat.id,
        thread.id,
        builder_id,
        "Ship the fixes",
        requested_by=requested_by,
    )
    again = (
        _record(
            db_uri,
            omni_id,
            chat.id,
            thread.id,
            builder_id,
            "Ship the fixes",
            requested_by=requested_by,
        )
        if twin
        else None
    )
    for _ in range(fillers):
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
    if acknowledged:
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
async def test_a_handed_off_row_carries_the_receiving_agents_avatar(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    builder_row = next(
        entry
        for entry in list_tasks(factory, ALICE, project_id=builder_id)["data"]
        if entry["id"] == hand.receiver.id
    )

    # Before the watch links the receiver, the thread names its board; after, the link does.
    for linked in (False, True):
        if linked:
            await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
        row = next(entry for entry in listed if entry["id"] == hand.sender.id)
        assert row["hand_off"]["agent_id"] == builder_id
        assert row["hand_off"]["agent_icon"] == builder_row["agent_icon"] is not None
        assert row["hand_off"]["agent_builtin"] is None
        assert row["agent_icon"] != builder_row["agent_icon"]


@pytest.mark.asyncio
async def test_a_delivered_hand_off_keeps_its_avatar_after_the_agent_is_renamed(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    before = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    icon = next(entry for entry in before if entry["id"] == hand.sender.id)["hand_off"][
        "agent_icon"
    ]
    assert SqlAlchemyProjectStore(db_uri).update(builder_id, user_id=ALICE, name="Builder 2")

    listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert row["hand_off"]["agent"] == "Builder"
    assert row["hand_off"]["agent_icon"] == icon is not None


@pytest.mark.asyncio
async def test_a_hand_off_thread_on_an_agent_the_row_doesnt_name_gives_no_avatar(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    thread = SqlAlchemyConversationStore(db_uri).create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    # Undelivered, and labeled with another agent's name but Builder's thread.
    ticket = SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        omni_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, omni_id),
        labels=[
            {"key": HANDED_OFF_LABEL, "value": "Someone else"},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )

    listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == ticket.id)
    assert row["hand_off"]["agent"] == "Someone else"
    assert row["hand_off"]["agent_id"] is None
    assert row["hand_off"]["agent_icon"] is None


def _undelivered_named(db_uri: str, omni_id: str, agent: str) -> Ticket:
    """Omni's chat handed a task to *agent*, which never got it: no thread, no receiving ticket."""
    return SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        omni_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, omni_id),
        labels=[{"key": HANDED_OFF_LABEL, "value": agent}],
    )


def _listed_hand_off(factory: Any, omni_id: str, ticket_id: str) -> dict[str, Any]:
    listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    return next(entry for entry in listed if entry["id"] == ticket_id)["hand_off"]


@pytest.mark.asyncio
async def test_an_undelivered_hand_off_takes_the_avatar_of_its_one_visible_agent_by_name(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    ticket = _undelivered_named(db_uri, omni_id, "Builder")

    hand_off = _listed_hand_off(factory, omni_id, ticket.id)
    assert hand_off["agent"] == "Builder"
    assert hand_off["session_id"] is None
    assert hand_off["agent_id"] == builder_id
    assert hand_off["agent_icon"] == agent_icon(builder_id, None, None) is not None
    assert hand_off["agent_builtin"] is None


@pytest.mark.asyncio
async def test_an_undelivered_hand_off_names_no_agent_when_two_visible_agents_share_the_name(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, _builder_id = await _boards(client, db_uri)
    # Names are unique within an owner, so the second Builder is Bob's, shared with Alice.
    twin_id = _agent_project(db_uri, owner=BOB, name="Builder", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{twin_id}/activate", headers=AS_BOB)
    assert activated.status_code == 200, activated.text
    SqlProjectShareProvider(db_uri).grant(
        SqlAlchemyProjectStore(db_uri).get(twin_id, user_id=BOB), ALICE, LEVEL_MANAGE, actor=BOB
    )
    ticket = _undelivered_named(db_uri, omni_id, "Builder")

    hand_off = _listed_hand_off(factory, omni_id, ticket.id)
    assert hand_off["agent"] == "Builder"
    assert hand_off["agent_id"] is None
    assert hand_off["agent_icon"] is None
    assert hand_off["agent_builtin"] is None


@pytest.mark.asyncio
async def test_an_undelivered_hand_off_names_no_agent_without_a_visible_agent_of_that_name(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, _builder_id = await _boards(client, db_uri)
    # An ordinary project named like the hand-off's agent isn't an agent, so it names none.
    SqlAlchemyProjectStore(db_uri).create(uuid.uuid4().hex, name="Ghost", user_id=ALICE, config={})
    ticket = _undelivered_named(db_uri, omni_id, "Ghost")

    hand_off = _listed_hand_off(factory, omni_id, ticket.id)
    assert hand_off["agent"] == "Ghost"
    assert hand_off["agent_id"] is None
    assert hand_off["agent_icon"] is None
    assert hand_off["agent_builtin"] is None


@pytest.mark.asyncio
async def test_a_name_match_never_overrides_a_hand_off_thread_on_another_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, _builder_id = await _boards(client, db_uri)
    other_id = _agent_project(db_uri, name="Other", builtin=None)
    thread = SqlAlchemyConversationStore(db_uri).create_conversation(
        title="Other", agent_id=IDENTITY_AGENT_ID, project_id=other_id
    )
    # Named for the visible Builder agent, but its thread is Other's board, which the row
    # doesn't name: the thread path decides, and it gives nothing.
    ticket = SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        omni_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, omni_id),
        labels=[
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )

    hand_off = _listed_hand_off(factory, omni_id, ticket.id)
    assert hand_off["agent_id"] is None
    assert hand_off["agent_icon"] is None


@pytest.mark.asyncio
async def test_the_receiver_starting_leaves_the_chats_ticket_where_it_is_on_its_event_path(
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

    kept = SqlAlchemyProjectTicketStore(db_uri).get_ticket(omni_id, hand.sender.id)
    assert kept is not None
    assert kept.stage_id == _first_stage(db_uri, omni_id)
    assert WAITING_LABEL in _labels(db_uri, omni_id, hand.sender.id)
    assert _lines(db_uri, omni_id, hand.sender.id) == []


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
    closed = _stages(db_uri, omni_id).get(finished.stage_id)
    assert closed.is_complete and closed.outcome != CANCELLED
    close, report = _lines(db_uri, omni_id, hand.sender.id)
    assert close == "Builder finished it."
    # The receiver's result follows the close as the task's latest update, fenced as data.
    assert "AGENT_RESULT" in report and "Ship the fixes" in report
    assert finished.latest_update == "Builder finished it: Ship the fixes"
    assert WAITING_LABEL not in _labels(db_uri, omni_id, hand.sender.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_the_chats_ticket_closed_by_its_receiver_gets_a_completion_date(
    client_for: Any,  # noqa: F811
    db_uri: str,
    cancel: bool,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    ends = _stages(db_uri, builder_id).end_stages
    end = next(stage for stage in ends if (stage.outcome == CANCELLED) == cancel)
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id, hand.receiver.id, actor=EventActor(user_id=ALICE), stage_id=end.id
    )

    _receiver_moved(factory, db_uri, builder_id, hand.receiver.id)

    closed = SqlAlchemyProjectTicketStore(db_uri).get_ticket(omni_id, hand.sender.id)
    assert closed is not None
    stages = _stages(db_uri, omni_id)
    assert stages.get(closed.stage_id).is_complete
    assert completed_at(factory, closed, stages) is not None


@pytest.mark.asyncio
async def test_a_finished_handed_off_row_keeps_the_receiving_agents_avatar(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    builder_row = next(
        entry
        for entry in list_tasks(factory, ALICE, project_id=builder_id)["data"]
        if entry["id"] == hand.receiver.id
    )
    done = _stages(db_uri, builder_id).end_stages[0]
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id, hand.receiver.id, actor=EventActor(user_id=ALICE), stage_id=done.id
    )
    _receiver_moved(factory, db_uri, builder_id, hand.receiver.id)

    listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert row["state"] == "done"
    assert row["hand_off"]["agent_id"] == builder_id
    assert row["hand_off"]["agent_icon"] == builder_row["agent_icon"] is not None
    assert row["hand_off"]["started"] is None and row["hand_off"]["stalled"] is False
    assert row["hand_off"]["asking"] is None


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
    assert WAITING_LABEL in healed
    stored = SqlAlchemyProjectTicketStore(db_uri).get_ticket(omni_id, hand.sender.id)
    assert stored is not None
    assert stored.stage_id == _first_stage(db_uri, omni_id)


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
    hand = _hand_off(db_uri, omni_id, builder_id, fillers=0)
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
    assert row["needs_you"] is True
    assert row["waiting_on"]["ticket_id"] == hand.receiver.id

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
    assert row["needs_you"] is False
    assert row["waiting_on"] is None


@pytest.mark.asyncio
async def test_two_records_of_one_request_show_one_row(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id, fillers=2, twin=True)
    assert hand.twin is not None
    assert hand.receiver.number == 3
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


@pytest.mark.asyncio
async def test_two_records_of_one_request_that_asks_show_one_row_with_the_ask(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id, fillers=2, twin=True)
    assert hand.twin is not None
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id,
        hand.receiver.id,
        actor=EventActor(user_id=ALICE),
        labels=[
            {"key": ASKED_BY_LABEL, "value": hand.chat.id},
            {"key": NEEDS_HUMAN_LABEL, "value": "Ship to production?"},
        ],
    )

    with patch(
        "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 60
    ):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    shown = [entry for entry in listed if entry["id"] in (hand.sender.id, hand.twin.id)]
    assert len(shown) == 1
    assert shown[0]["needs_you"] is True
    assert [entry["ticket_id"] for entry in shown[0]["waiting_on_all"]] == [hand.receiver.id]


@pytest.mark.asyncio
async def test_an_ask_on_a_board_the_viewer_cannot_reach_does_not_need_them(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id,
        hand.receiver.id,
        actor=EventActor(user_id=ALICE),
        labels=[
            {"key": ASKED_BY_LABEL, "value": hand.chat.id},
            {"key": NEEDS_HUMAN_LABEL, "value": "Ship to production?"},
        ],
    )
    shares = SqlProjectShareProvider(db_uri)
    projects = SqlAlchemyProjectStore(db_uri)

    def bobs_row() -> dict[str, Any]:
        with patch(
            "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 60
        ):
            listed = list_tasks(factory, BOB, show="all", project_id=omni_id)["data"]
        return next(entry for entry in listed if entry["id"] == hand.sender.id)

    # A Manager of the chat's board only: the ask is on a board Bob can't answer on.
    shares.grant(projects.get(omni_id, user_id=ALICE), BOB, LEVEL_MANAGE, actor=ALICE)
    row = bobs_row()
    assert row["hand_off"]["asking"] is not None
    assert row["needs_you"] is False
    assert row["waiting_on"] is None
    assert row["waiting_on_all"] == []

    # Once he manages the agent's board too, the question is his.
    shares.grant(projects.get(builder_id, user_id=ALICE), BOB, LEVEL_MANAGE, actor=ALICE)
    row = bobs_row()
    assert row["needs_you"] is True
    assert row["waiting_on"]["ticket_id"] == hand.receiver.id


async def _hand_off_ask(
    client: Any, omni_id: str, ticket_id: str, headers: dict[str, str] = HEADERS
) -> Any:
    """The question down the task's hand-off, as its panel reads it with its sub-tasks."""
    read = await client.get(
        f"/v1/projects/{omni_id}/tickets/{ticket_id}/sub-tasks", headers=headers
    )
    assert read.status_code == 200, read.text
    return read.json()["hand_off_ask"]


async def _asking_hand_off(
    client: Any, factory: Any, db_uri: str, *, requested_by: str | None = None
) -> tuple[str, str, Any]:
    """A linked hand-off whose receiving ticket asks a question; returns both boards and it."""
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id, requested_by=requested_by)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id,
        hand.receiver.id,
        actor=EventActor(user_id=ALICE),
        labels=[
            {"key": ASKED_BY_LABEL, "value": hand.chat.id},
            {"key": NEEDS_HUMAN_LABEL, "value": "Ship to production?"},
        ],
    )
    return omni_id, builder_id, hand


@pytest.mark.asyncio
async def test_a_hand_offs_question_is_read_with_the_tasks_sub_tasks(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id, hand = await _asking_hand_off(client, factory, db_uri)

    assert await _hand_off_ask(client, omni_id, hand.sender.id) == {
        "project_id": builder_id,
        "ticket_id": hand.receiver.id,
        "number": hand.receiver.number,
        "title": "Ship the fixes",
        "project_name": "Builder",
    }

    # Answered, the receiver asks nothing, so neither does the task.
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id,
        hand.receiver.id,
        actor=EventActor(user_id=ALICE),
        labels=[{"key": ASKED_BY_LABEL, "value": hand.chat.id}],
    )
    assert await _hand_off_ask(client, omni_id, hand.sender.id) is None


@pytest.mark.asyncio
async def test_a_hand_offs_receiver_is_the_tasks_one_sub_task_in_its_panel(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id, hand = await _asking_hand_off(client, factory, db_uri)

    async def panel() -> list[dict[str, Any]]:
        read = await client.get(
            f"/v1/projects/{omni_id}/tickets/{hand.sender.id}/sub-tasks", headers=HEADERS
        )
        assert read.status_code == 200, read.text
        return read.json()["data"]

    (row,) = await panel()
    assert (row["project_id"], row["ticket_id"]) == (builder_id, hand.receiver.id)
    assert row["title"] == "Ship the fixes"
    assert row["question"] == "Ship to production?"
    assert row["editable"] is False and row["hidden"] is False

    # It's not the task's child, so the sub-task edits refuse it.
    renamed = await client.patch(
        f"/v1/projects/{omni_id}/tickets/{hand.sender.id}/sub-tasks",
        headers=HEADERS,
        json={
            "child_ticket_id": hand.receiver.id,
            "child_project_id": builder_id,
            "title": "Renamed",
        },
    )
    assert renamed.status_code == 400, renamed.text

    # A finished task's hand-off is history, as on the Tasks list.
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        omni_id, hand.sender.id, actor=EventActor(user_id=ALICE), stage_id=DONE
    )
    assert await panel() == []


@pytest.mark.asyncio
async def test_a_hand_offs_question_on_a_board_the_viewer_cannot_reach_is_not_shown(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id, hand = await _asking_hand_off(client, factory, db_uri)
    shares = SqlProjectShareProvider(db_uri)
    projects = SqlAlchemyProjectStore(db_uri)

    shares.grant(projects.get(omni_id, user_id=ALICE), BOB, LEVEL_MANAGE, actor=ALICE)
    assert await _hand_off_ask(client, omni_id, hand.sender.id, AS_BOB) is None

    shares.grant(projects.get(builder_id, user_id=ALICE), BOB, LEVEL_MANAGE, actor=ALICE)
    shown = await _hand_off_ask(client, omni_id, hand.sender.id, AS_BOB)
    assert shown is not None and shown["ticket_id"] == hand.receiver.id


@pytest.mark.asyncio
async def test_an_unlinked_or_finished_task_reads_no_hand_off_question(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, _builder_id, hand = await _asking_hand_off(client, factory, db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    plain = tickets.create_ticket(
        omni_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, omni_id),
        labels=[],
    )
    assert await _hand_off_ask(client, omni_id, plain.id) is None

    tickets.update_ticket(omni_id, hand.sender.id, actor=EventActor(user_id=ALICE), stage_id=DONE)
    assert await _hand_off_ask(client, omni_id, hand.sender.id) is None


@pytest.mark.asyncio
async def test_an_unreadable_receiver_leaves_the_tasks_sub_tasks_readable(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, _builder_id, hand = await _asking_hand_off(client, factory, db_uri)

    with patch(
        "omnigent.omni_agents.hand_off_link.linked_receiver", side_effect=RuntimeError("down")
    ):
        assert await _hand_off_ask(client, omni_id, hand.sender.id) is None


@pytest.mark.asyncio
async def test_an_unreadable_asking_board_leaves_the_tasks_sub_tasks_readable(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id, hand = await _asking_hand_off(client, factory, db_uri)
    read_project = factory.project
    waiting = {"project_id": builder_id, "ticket_id": "t", "number": 1, "title": "x"}

    def project(project_id: str, **kwargs: Any) -> Any:
        if project_id == builder_id:
            raise RuntimeError("down")
        return read_project(project_id, **kwargs)

    with (
        patch("omnigent.omni_agents.hand_off_link.hand_off_waiting", return_value=waiting),
        patch.object(factory, "project", side_effect=project),
    ):
        assert await _hand_off_ask(client, omni_id, hand.sender.id) is None


@pytest.mark.asyncio
async def test_the_receivers_ticket_folds_into_the_handed_off_row_across_boards(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    assert _labels(db_uri, omni_id, hand.sender.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{hand.receiver.id}"
    )

    with patch(
        "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 60
    ):
        listed = list_tasks(factory, ALICE, show="all")["data"]
    ids = [entry["id"] for entry in listed]
    assert hand.sender.id in ids
    assert hand.receiver.id not in ids
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert [sub["id"] for sub in row["sub_tasks"]] == [hand.receiver.id]
    assert row["sub_tasks"][0]["project_id"] == builder_id
    assert row["hand_off"]["their_task"] == f"T-{hand.receiver.number}"


def _bobs_list(factory: Any, hand: SimpleNamespace, omni_id: str) -> list[dict[str, Any]]:
    """Omni's board as Bob, a Manager there who isn't its owner, lists every task on it."""
    with patch(
        "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 60
    ):
        return list_tasks(factory, BOB, show="all", project_id=omni_id)["data"]


@pytest.mark.asyncio
async def test_a_receiver_the_list_does_not_show_is_the_hand_off_rows_one_sub_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    shares = SqlProjectShareProvider(db_uri)
    projects = SqlAlchemyProjectStore(db_uri)
    shares.grant(projects.get(omni_id, user_id=ALICE), BOB, LEVEL_MANAGE, actor=ALICE)

    # The agent's board isn't Bob's to read, so its ticket isn't shown to him.
    row = next(
        entry for entry in _bobs_list(factory, hand, omni_id) if entry["id"] == hand.sender.id
    )
    assert row["hand_off"]["their_task"] == f"T-{hand.receiver.number}"
    assert row["sub_tasks"] == []

    shares.grant(projects.get(builder_id, user_id=ALICE), BOB, LEVEL_READ, actor=ALICE)
    listed = _bobs_list(factory, hand, omni_id)
    assert hand.receiver.id not in [entry["id"] for entry in listed]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert [
        (sub["id"], sub["number"], sub["title"], sub["project_id"], sub["stage"]["id"])
        for sub in row["sub_tasks"]
    ] == [
        (
            hand.receiver.id,
            hand.receiver.number,
            "Ship the fixes",
            builder_id,
            _first_stage(db_uri, builder_id),
        )
    ]
    assert row["sub_tasks"][0]["agent"] == "Builder"
    assert row["sub_tasks"][0]["ask"] is None
    # Progress counts the ticket's own sub-tasks; the hand-off's sync is what closes it.
    assert row["progress"] is None

    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id, hand.receiver.id, actor=EventActor(user_id=ALICE), stage_id="in_progress"
    )
    row = next(
        entry for entry in _bobs_list(factory, hand, omni_id) if entry["id"] == hand.sender.id
    )
    assert row["sub_tasks"][0]["stage"]["id"] == "in_progress"


@pytest.mark.asyncio
async def test_a_receivers_question_shows_on_its_sub_task_and_waits_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id,
        hand.receiver.id,
        actor=EventActor(user_id=ALICE),
        labels=[
            {"key": ASKED_BY_LABEL, "value": hand.chat.id},
            {"key": NEEDS_HUMAN_LABEL, "value": "Ship to production?"},
        ],
    )
    shares = SqlProjectShareProvider(db_uri)
    projects = SqlAlchemyProjectStore(db_uri)
    for project_id in (omni_id, builder_id):
        shares.grant(projects.get(project_id, user_id=ALICE), BOB, LEVEL_MANAGE, actor=ALICE)

    row = next(
        entry for entry in _bobs_list(factory, hand, omni_id) if entry["id"] == hand.sender.id
    )
    assert [entry["ticket_id"] for entry in row["waiting_on_all"]] == [hand.receiver.id]
    (sub,) = row["sub_tasks"]
    assert sub["id"] == hand.receiver.id
    assert sub["ask"] == row["waiting_on"]["ask"]
    assert sub["needs_you"] is True


@pytest.mark.asyncio
async def test_a_receiver_already_under_its_own_task_is_not_listed_twice(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    store = SqlAlchemyProjectTicketStore(db_uri)
    plan = store.create_ticket(
        omni_id,
        title="Plan the release",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, omni_id),
    )
    store.place_child(
        TicketRef(omni_id, plan.id),
        TicketRef(builder_id, hand.receiver.id),
        position=None,
        actor=EventActor(user_id=ALICE),
    )
    shares = SqlProjectShareProvider(db_uri)
    projects = SqlAlchemyProjectStore(db_uri)
    for project_id in (omni_id, builder_id):
        shares.grant(projects.get(project_id, user_id=ALICE), BOB, LEVEL_MANAGE, actor=ALICE)

    listed = _bobs_list(factory, hand, omni_id)
    shown = [sub["id"] for entry in listed for sub in entry["sub_tasks"]]
    assert shown.count(hand.receiver.id) == 1
    plan_row = next(entry for entry in listed if entry["id"] == plan.id)
    assert [sub["id"] for sub in plan_row["sub_tasks"]] == [hand.receiver.id]


@pytest.mark.asyncio
async def test_an_unlinked_hand_off_has_no_sub_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id, acknowledged=False, fillers=0)
    # A second hand-off from the chat, so the receiver can't be guessed without an answer.
    _record(db_uri, omni_id, hand.chat.id, hand.thread.id, builder_id, "Something else")
    shares = SqlProjectShareProvider(db_uri)
    projects = SqlAlchemyProjectStore(db_uri)
    for project_id in (omni_id, builder_id):
        shares.grant(projects.get(project_id, user_id=ALICE), BOB, LEVEL_MANAGE, actor=ALICE)

    row = next(
        entry for entry in _bobs_list(factory, hand, omni_id) if entry["id"] == hand.sender.id
    )
    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, hand.sender.id)
    assert row["sub_tasks"] == []


def _receiver(db_uri: str, builder_id: str, chat_id: str, title: str) -> Ticket:
    return SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        builder_id,
        title=title,
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, builder_id),
        labels=[{"key": ASKED_BY_LABEL, "value": chat_id}],
    )


@pytest.mark.asyncio
async def test_unacknowledged_hand_offs_link_by_title_and_a_wrong_guess_is_undone(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    menu = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Keep the menu on screen")
    pill = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Hide the pill")
    # Only the second request's ticket is filed so far, and neither agent replied in the chat.
    pill_ticket = _receiver(db_uri, builder_id, chat.id, "Hide the pill")
    # As an earlier guess left it: the first request linked to the other request's ticket.
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        omni_id,
        menu.id,
        actor=EventActor(user_id=ALICE),
        labels=[
            *menu.labels,
            {"key": HAND_OFF_TASK_LABEL, "value": f"{builder_id}:{pill_ticket.id}"},
        ],
    )

    # The pass may read either hand-off first; the second pass sees the first one's change.
    for _ in range(2):
        await _watch(factory, db_uri, pill.created_at + 60).check_once()

    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, menu.id)
    assert _labels(db_uri, omni_id, pill.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{pill_ticket.id}"
    )

    menu_ticket = _receiver(db_uri, builder_id, chat.id, "Keep the menu on screen")
    await _watch(factory, db_uri, menu_ticket.created_at + 60).check_once()
    assert _labels(db_uri, omni_id, menu.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{menu_ticket.id}"
    )


@pytest.mark.asyncio
async def test_a_receiver_retyped_with_curly_quotes_is_the_request_by_its_title(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Keep the menu on screen")
    steps = _record(
        db_uri, omni_id, chat.id, thread.id, builder_id, 'Call a plan\'s items "steps"'
    )
    filed = _receiver(db_uri, builder_id, chat.id, "Call a plan’s items “steps”")

    await _watch(factory, db_uri, filed.created_at + 60).check_once()

    assert _labels(db_uri, omni_id, steps.id)[HAND_OFF_TASK_LABEL] == f"{builder_id}:{filed.id}"


@pytest.mark.asyncio
async def test_an_unacknowledged_receiver_with_another_title_is_not_guessed_for_a_busy_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    first = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Ship the fixes")
    _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Write the docs")
    _receiver(db_uri, builder_id, chat.id, "Docs pass for the release")

    await _watch(factory, db_uri, first.created_at + 60).check_once()

    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, first.id)


@pytest.mark.asyncio
async def test_a_second_hand_off_whose_ack_names_no_candidate_links_to_nothing(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    first = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Ship the fixes")
    second = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Write the docs")
    for _ in range(2):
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
    _acknowledge(conversations, chat.id, thread.id, first.number, receiver.number)
    # No ticket of the chat's on Builder's board carries this number.
    _acknowledge(conversations, chat.id, thread.id, second.number, receiver.number + 90)

    await _watch(factory, db_uri, second.created_at + 60).check_once()

    assert _labels(db_uri, omni_id, first.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{receiver.id}"
    )
    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, second.id)
    stored = tickets.get_ticket(omni_id, second.id)
    assert stored is not None
    assert stored.stage_id == _first_stage(db_uri, omni_id)
    assert WAITING_LABEL in _labels(db_uri, omni_id, second.id)


@pytest.mark.asyncio
async def test_a_forged_sender_with_matching_labels_gets_no_sync_and_no_asking(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    # Matching labels, but the server never delivered a hand-off into the thread for it.
    forged = tickets.create_ticket(
        omni_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, omni_id),
        labels=[
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": WAITING_LABEL, "value": "on Builder, which does it"},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )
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
        labels=[
            {"key": ASKED_BY_LABEL, "value": chat.id},
            {"key": NEEDS_HUMAN_LABEL, "value": "Which branch?"},
        ],
    )
    _acknowledge(conversations, chat.id, thread.id, forged.number, receiver.number)

    await _watch(factory, db_uri, forged.created_at + 60).check_once()
    done = next(stage for stage in _stages(db_uri, builder_id).end_stages if stage.outcome == DONE)
    tickets.update_ticket(
        builder_id, receiver.id, actor=EventActor(user_id=ALICE), stage_id=done.id
    )
    _receiver_moved(factory, db_uri, builder_id, receiver.id)

    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, forged.id)
    stored = tickets.get_ticket(omni_id, forged.id)
    assert stored is not None
    assert linked_receiver(factory, stored) is None
    assert stored.stage_id == _first_stage(db_uri, omni_id)
    assert WAITING_LABEL in _labels(db_uri, omni_id, forged.id)
    assert _lines(db_uri, omni_id, forged.id) == []
    with patch("omnigent.factory.global_tasks.now_epoch", return_value=forged.created_at + 60):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == forged.id)
    assert row["hand_off"]["asking"] is None


@pytest.mark.asyncio
async def test_a_receiver_cancelled_closes_the_chats_ticket_as_cancelled(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    cancelled = next(
        stage for stage in _stages(db_uri, builder_id).end_stages if stage.outcome == CANCELLED
    )
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id, hand.receiver.id, actor=EventActor(user_id=ALICE), stage_id=cancelled.id
    )

    _receiver_moved(factory, db_uri, builder_id, hand.receiver.id)

    stored = SqlAlchemyProjectTicketStore(db_uri).get_ticket(omni_id, hand.sender.id)
    assert stored is not None
    closed = _stages(db_uri, omni_id).get(stored.stage_id)
    assert closed.is_complete and closed.outcome == CANCELLED
    close, report = _lines(db_uri, omni_id, hand.sender.id)
    assert close == "Builder cancelled it."
    # The receiver's result follows the close as the task's latest update, fenced as data.
    assert "AGENT_RESULT" in report and "Ship the fixes" in report
    assert stored.latest_update == "Builder cancelled it: Ship the fixes"
    assert WAITING_LABEL not in _labels(db_uri, omni_id, hand.sender.id)


@pytest.mark.asyncio
async def test_a_receiver_that_never_replied_in_chat_links_and_the_hand_off_is_not_flagged(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id, acknowledged=False)
    late = hand.sender.created_at + HAND_OFF_STALL_SECONDS + 60

    await _watch(factory, db_uri, late).check_once()
    await _watch(factory, db_uri, late + 60).check_once()

    labels = _labels(db_uri, omni_id, hand.sender.id)
    assert labels[HAND_OFF_TASK_LABEL] == f"{builder_id}:{hand.receiver.id}"
    assert STUCK_LABEL not in labels
    with patch("omnigent.factory.global_tasks.now_epoch", return_value=late):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert row["hand_off"]["started"] is True
    assert row["hand_off"]["their_task"] == f"T-{hand.receiver.number}"
    assert row["stuck"] is False


@pytest.mark.asyncio
async def test_a_question_on_the_receivers_sub_task_is_pointed_at(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _hand_off(db_uri, omni_id, builder_id)
    await _watch(factory, db_uri, hand.sender.created_at + 60).check_once()
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    sub_task = tickets.create_ticket(
        builder_id,
        title="Install the dependencies",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, builder_id),
        labels=[{"key": NEEDS_HUMAN_LABEL, "value": "OK to run npm install?"}],
    )
    tickets.place_child(
        TicketRef(builder_id, hand.receiver.id),
        TicketRef(builder_id, sub_task.id),
        position=None,
        actor=EventActor(user_id=ALICE),
    )

    with patch(
        "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 60
    ):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert row["hand_off"]["asking"] == {"project_id": builder_id, "ticket_id": sub_task.id}
    # The person's own task needs them, with the question, answered on the sub-task.
    assert row["needs_you"] is True
    assert row["waiting_on"]["project_id"] == builder_id
    assert row["waiting_on"]["ticket_id"] == sub_task.id
    assert row["waiting_on"]["needs_human"] == "OK to run npm install?"
    assert row["waiting_on_all"] == [row["waiting_on"]]


def _older_request(
    db_uri: str, omni_id: str, chat_id: str, thread_id: str, title: str, *, sent_by: str
) -> Ticket:
    """A request handed off before the server recorded each delivery: only its message is
    in the thread, as the peer message *sent_by*'s session sent it."""
    sender = SqlAlchemyProjectTicketStore(db_uri).create_ticket(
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
    text = (
        f"[Message from session {sent_by}]\n"
        f"Omni recorded this as T-{sender.number} and handed it to you.\n\n{title}"
    )
    data = MessageData(role="user", content=[{"type": "input_text", "text": text}])
    SqlAlchemyConversationStore(db_uri).append(
        thread_id, [NewConversationItem(response_id="turn-1", type="message", data=data)]
    )
    return sender


def _filed_from_thread(db_uri: str, builder_id: str, thread_id: str, title: str) -> Ticket:
    return SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        builder_id,
        title=title,
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, builder_id),
        labels=[{"key": HAND_OFF_CHAT_LABEL, "value": thread_id}],
    )


@pytest.mark.asyncio
async def test_a_request_sent_before_delivery_records_links_by_its_message_and_title(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    menus = _older_request(db_uri, omni_id, chat.id, thread.id, "Composer menus", sent_by=chat.id)
    other = _older_request(db_uri, omni_id, chat.id, thread.id, "Thread messages", sent_by=chat.id)
    receiver = _filed_from_thread(db_uri, builder_id, thread.id, "Composer menus")

    for _ in range(2):
        await _watch(factory, db_uri, receiver.created_at + 60).check_once()

    assert _labels(db_uri, omni_id, menus.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{receiver.id}"
    )
    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, other.id)
    with patch("omnigent.factory.global_tasks.now_epoch", return_value=receiver.created_at + 60):
        listed = list_tasks(factory, ALICE)["data"]
    assert [row["title"] for row in listed].count("Composer menus") == 1


@pytest.mark.asyncio
async def test_a_request_message_from_another_session_is_no_proof(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    sender = _older_request(
        db_uri, omni_id, chat.id, thread.id, "Composer menus", sent_by="someone-else"
    )
    receiver = _filed_from_thread(db_uri, builder_id, thread.id, "Composer menus")

    await _watch(factory, db_uri, receiver.created_at + 60).check_once()

    assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, sender.id)


def _chat_headers(db_uri: str, chat_id: str, owner: str) -> dict[str, str]:
    """Headers of a verified request from *owner*'s existing chat, as its agent session."""
    SqlAlchemyPermissionStore(db_uri).ensure_user(owner)
    SqlAlchemyPermissionStore(db_uri).grant(owner, chat_id, LEVEL_OWNER)
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(chat_id, token_bound_runner_id(token))
    return {
        "X-Forwarded-Email": owner,
        ORCHESTRATION_SOURCE_HEADER: chat_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


@pytest.mark.asyncio
async def test_a_chat_reads_the_agent_its_task_went_to_and_the_question_it_waits_on(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """The chat's ticket reads the receiving ticket's state and its question, and nothing
    of the rest of that board: a chat with no hand-off link is refused as before."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    unregister = _register(client)
    try:
        await _readback_checks(client, factory, db_uri)
    finally:
        for stop in unregister:
            stop()


async def _readback_checks(client: Any, factory: Any, db_uri: str) -> None:
    # Recorded as omni_task_record records a task: the person requested it, and it is labeled.
    omni_id, builder_id, hand = await _asking_hand_off(client, factory, db_uri, requested_by=ALICE)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    stored = tickets.get_ticket(omni_id, hand.sender.id)
    assert stored is not None
    tickets.update_ticket(
        omni_id,
        hand.sender.id,
        actor=EventActor(user_id=ALICE),
        labels=[*stored.labels, {"key": TASK_LABEL_KEY, "value": ""}],
    )
    chat = _chat_headers(db_uri, hand.chat.id, ALICE)

    failed, got = await _call(client, chat, "ticket_get", ticket_id=hand.sender.id)

    assert not failed, got
    receiving = got["receiving_ticket"]
    assert receiving["agent"] == "Builder"
    assert (receiving["project_id"], receiving["ticket_id"]) == (builder_id, hand.receiver.id)
    assert receiving["title"] == "Ship the fixes" and receiving["is_complete"] is False
    assert receiving["waiting"]["ticket_id"] == hand.receiver.id
    assert receiving["waiting"]["ask"]["question"] == "Ship to production?"
    assert receiving["waiting"]["project_name"] == "Builder"

    # Builder's board itself stays closed to the chat that handed the task off.
    failed, text = await _call(
        client, chat, "project_board_read", parse_json=False, project_id=builder_id
    )
    assert failed and text == "Project not found"

    # A person reads the receiving ticket only where they can read the receiving board.
    shares = SqlProjectShareProvider(db_uri)
    projects = SqlAlchemyProjectStore(db_uri)
    shares.grant(projects.get(omni_id, user_id=ALICE), BOB, LEVEL_READ, actor=ALICE)
    viewer = await client.get(f"/v1/projects/{omni_id}/tickets/{hand.sender.id}", headers=AS_BOB)
    assert viewer.status_code == 200, viewer.text
    assert "receiving_ticket" not in viewer.json()
    shares.grant(projects.get(builder_id, user_id=ALICE), BOB, LEVEL_READ, actor=ALICE)
    viewer = await client.get(f"/v1/projects/{omni_id}/tickets/{hand.sender.id}", headers=AS_BOB)
    assert viewer.status_code == 200, viewer.text
    # Read-only, Bob can't answer the question, so it isn't shown to him as waiting on him.
    assert viewer.json()["receiving_ticket"]["title"] == "Ship the fixes"
    assert viewer.json()["receiving_ticket"]["waiting"] is None

    # An agent with no hand-off link can't reach the task, its receiver, or Builder's board.
    other_id = _agent_project(db_uri, name="Other", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{other_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    stranger = _chat_headers(
        db_uri,
        SqlAlchemyConversationStore(db_uri)
        .create_conversation(title="Other", agent_id=IDENTITY_AGENT_ID, project_id=other_id)
        .id,
        ALICE,
    )
    failed, text = await _call(
        client, stranger, "ticket_get", parse_json=False, ticket_id=hand.sender.id
    )
    assert failed and text == "Ticket not found"
    failed, text = await _call(
        client, stranger, "project_board_read", parse_json=False, project_id=builder_id
    )
    assert failed and text == "Project not found"
    failed, text = await _call(
        client, stranger, "ticket_get", parse_json=False, ticket_id=hand.receiver.id
    )
    assert failed and text == "Ticket not found"


def _chat_on(db_uri: str, omni_id: str) -> dict[str, str]:
    """Headers of another verified session on Omni's board, not the hand-off's chat."""
    chat = SqlAlchemyConversationStore(db_uri).create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    return _chat_headers(db_uri, chat.id, ALICE)


def _mark_task(db_uri: str, project_id: str, ticket_id: str) -> None:
    """Label the chat's ticket as a task, as omni_task_record does, so the chat can read it."""
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    stored = tickets.get_ticket(project_id, ticket_id)
    assert stored is not None
    tickets.update_ticket(
        project_id,
        ticket_id,
        actor=EventActor(user_id=ALICE),
        labels=[*stored.labels, {"key": TASK_LABEL_KEY, "value": ""}],
    )


def _end_stage(db_uri: str, project_id: str, outcome: str) -> str:
    return next(
        stage.id
        for stage in _stages(db_uri, project_id).stages
        if stage.is_complete and stage.outcome == outcome
    )


@pytest.mark.asyncio
async def test_only_the_hand_offs_chat_reads_a_receiving_ticket_unless_its_board_is_a_reader(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Another session on the chat's board reads the receiving ticket only once that board is
    a reader of the receiver's board, which is the task panel's own reach."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    unregister = _register(client)
    try:
        omni_id, builder_id, hand = await _asking_hand_off(
            client, factory, db_uri, requested_by=ALICE
        )
        _mark_task(db_uri, omni_id, hand.sender.id)
        chat = _chat_headers(db_uri, hand.chat.id, ALICE)
        other = _chat_on(db_uri, omni_id)

        failed, got = await _call(client, chat, "ticket_get", ticket_id=hand.sender.id)
        assert not failed, got
        assert got["receiving_ticket"]["ticket_id"] == hand.receiver.id

        failed, got = await _call(client, other, "ticket_get", ticket_id=hand.sender.id)
        assert not failed, got
        assert got["id"] == hand.sender.id and "receiving_ticket" not in got

        factory.settings.update(
            builder_id, actor_user_id=ALICE, changes={"board_readers": [omni_id]}
        )
        failed, got = await _call(client, other, "ticket_get", ticket_id=hand.sender.id)
        assert not failed, got
        assert got["receiving_ticket"]["ticket_id"] == hand.receiver.id
        assert got["receiving_ticket"]["waiting"]["ticket_id"] == hand.receiver.id
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_chat_whose_ticket_is_unlinked_or_finished_reads_no_receiving_ticket(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    unregister = _register(client)
    try:
        omni_id, _builder_id, hand = await _asking_hand_off(
            client, factory, db_uri, requested_by=ALICE
        )
        _mark_task(db_uri, omni_id, hand.sender.id)
        chat = _chat_headers(db_uri, hand.chat.id, ALICE)
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        linked = tickets.get_ticket(omni_id, hand.sender.id)
        assert linked is not None
        actor = EventActor(user_id=ALICE)

        failed, got = await _call(client, chat, "ticket_get", ticket_id=hand.sender.id)
        assert not failed, got
        assert got["receiving_ticket"]["ticket_id"] == hand.receiver.id

        tickets.update_ticket(
            omni_id,
            hand.sender.id,
            actor=actor,
            labels=[label for label in linked.labels if label["key"] != HAND_OFF_TASK_LABEL],
        )
        failed, got = await _call(client, chat, "ticket_get", ticket_id=hand.sender.id)
        assert not failed, got
        assert "receiving_ticket" not in got

        tickets.update_ticket(omni_id, hand.sender.id, actor=actor, labels=linked.labels)
        failed, got = await _call(client, chat, "ticket_get", ticket_id=hand.sender.id)
        assert not failed, got
        assert got["receiving_ticket"]["ticket_id"] == hand.receiver.id

        tickets.update_ticket(
            omni_id,
            hand.sender.id,
            actor=actor,
            stage_id=_end_stage(db_uri, omni_id, DONE),
        )
        failed, got = await _call(client, chat, "ticket_get", ticket_id=hand.sender.id)
        assert not failed, got
        assert "receiving_ticket" not in got
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_finished_or_dropped_receiver_reads_complete_with_no_question(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    unregister = _register(client)
    try:
        omni_id, builder_id, hand = await _asking_hand_off(
            client, factory, db_uri, requested_by=ALICE
        )
        _mark_task(db_uri, omni_id, hand.sender.id)
        chat = _chat_headers(db_uri, hand.chat.id, ALICE)
        tickets = SqlAlchemyProjectTicketStore(db_uri)

        failed, got = await _call(client, chat, "ticket_get", ticket_id=hand.sender.id)
        assert not failed, got
        assert got["receiving_ticket"]["is_complete"] is False
        assert got["receiving_ticket"]["waiting"]["ask"]["question"] == "Ship to production?"

        for outcome in (DONE, CANCELLED):
            tickets.update_ticket(
                builder_id,
                hand.receiver.id,
                actor=EventActor(user_id=ALICE),
                stage_id=_end_stage(db_uri, builder_id, outcome),
            )
            failed, got = await _call(client, chat, "ticket_get", ticket_id=hand.sender.id)
            assert not failed, got
            assert got["receiving_ticket"]["is_complete"] is True
            assert got["receiving_ticket"]["waiting"] is None
    finally:
        for stop in unregister:
            stop()
