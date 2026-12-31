"""A receiver filed with its hand-off request's reference links to the chat's ticket exactly.

The reference links only when the server delivered that request to the receiver's board for
the chat the receiver names as its asker; anything else is a forged reference and links
nothing, at filing or on the failure watch's pass.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.stall import HANDED_OFF_LABEL, WAITING_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, Ticket
from omnigent.omni_agents.hand_off_link import HAND_OFF_TASK_LABEL, link_by_reference
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_REF_LABEL,
    HAND_OFF_THREAD_LABEL,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _agent_project
from tests.server.test_omni_failure_watch import _first_stage
from tests.server.test_omni_hand_off_link import _boards, _labels, _record, _watch


def _chat_and_thread(db_uri: str, omni_id: str, builder_id: str) -> tuple[Any, Any]:
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    return chat, thread


def _file(
    db_uri: str, board_id: str, asker: str, reference: str, *, filler: bool = True
) -> Ticket:
    """The receiving agent's ticket, filed with the request's reference and its asking chat."""
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    if filler:
        # Another ticket first, so the receiver's number differs from the chat's.
        tickets.create_ticket(
            board_id,
            title="Earlier work",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, board_id),
            labels=[],
        )
    return tickets.create_ticket(
        board_id,
        title="Ship the fixes",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, board_id),
        labels=[
            {"key": ASKED_BY_LABEL, "value": asker},
            {"key": HAND_OFF_REF_LABEL, "value": reference},
        ],
    )


def _row(factory: Any, omni_id: str, ticket_id: str, now: float) -> dict[str, Any]:
    with patch("omnigent.factory.global_tasks.now_epoch", return_value=now):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    return next(entry for entry in listed if entry["id"] == ticket_id)


@pytest.mark.asyncio
async def test_a_receiver_filed_with_the_reference_links_at_once_without_an_acknowledgement(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    chat, thread = _chat_and_thread(db_uri, omni_id, builder_id)
    sender = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Ship the fixes")
    receiver = _file(db_uri, builder_id, chat.id, f"{omni_id}:{sender.id}")

    # No watch pass and no reply in the chat: filing alone links it.
    linked = link_by_reference(factory, receiver)

    assert linked is not None and linked.id == sender.id
    assert _labels(db_uri, omni_id, sender.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{receiver.id}"
    )
    row = _row(factory, omni_id, sender.id, sender.created_at + 1)
    assert row["hand_off"]["started"] is True
    assert row["hand_off"]["their_task"] == f"T-{receiver.number}"


@pytest.mark.asyncio
async def test_the_watch_links_each_referenced_receiver_where_guessing_could_not(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    chat, thread = _chat_and_thread(db_uri, omni_id, builder_id)
    first = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Ship the fixes")
    second = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Tag the release")
    # Filed in the other order, and neither linked at filing: two free candidates, no reply.
    for_second = _file(db_uri, builder_id, chat.id, f"{omni_id}:{second.id}")
    for_first = _file(db_uri, builder_id, chat.id, f"{omni_id}:{first.id}", filler=False)

    await _watch(factory, db_uri, second.created_at + 60).check_once()

    assert _labels(db_uri, omni_id, first.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{for_first.id}"
    )
    assert _labels(db_uri, omni_id, second.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{for_second.id}"
    )


@pytest.mark.asyncio
async def test_a_forged_reference_never_links(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    other_id = _agent_project(db_uri, name="Other", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{other_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat, thread = _chat_and_thread(db_uri, omni_id, builder_id)
    elsewhere, _ = _chat_and_thread(db_uri, omni_id, builder_id)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    # Labeled as a hand-off, but the server never delivered its request.
    undelivered = tickets.create_ticket(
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
    delivered = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Ship the fixes")
    forgeries = [
        _file(db_uri, builder_id, chat.id, f"{omni_id}:{undelivered.id}"),
        # The request went to Builder's board, not this one.
        _file(db_uri, other_id, chat.id, f"{omni_id}:{delivered.id}"),
        # Filed for another chat's request.
        _file(db_uri, builder_id, elsewhere.id, f"{omni_id}:{delivered.id}"),
        # Names no ticket at all, so it is never taken as a guess for the delivered one.
        _file(db_uri, builder_id, chat.id, f"{omni_id}:{'0' * 32}"),
    ]

    assert all(link_by_reference(factory, forged) is None for forged in forgeries)
    await _watch(factory, db_uri, delivered.created_at + 60).check_once()

    for sender in (undelivered, delivered):
        assert HAND_OFF_TASK_LABEL not in _labels(db_uri, omni_id, sender.id)
    row = _row(factory, omni_id, delivered.id, delivered.created_at + 60)
    assert row["hand_off"]["their_task"] is None


@pytest.mark.asyncio
async def test_a_link_made_by_reference_holds_on_later_passes(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    chat, thread = _chat_and_thread(db_uri, omni_id, builder_id)
    _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Ship the fixes")
    # Not the only hand-off to that agent, and the receiver is titled differently.
    second = _record(db_uri, omni_id, chat.id, thread.id, builder_id, "Tag the release")
    receiver = _file(db_uri, builder_id, chat.id, f"{omni_id}:{second.id}")
    assert link_by_reference(factory, receiver) is not None

    for minutes in (1, 5, 9):
        await _watch(factory, db_uri, second.created_at + 60 * minutes).check_once()

    events = SqlAlchemyProjectTicketStore(db_uri).list_events(omni_id, second.id, limit=100)
    kinds = [
        event.payload.get("failure_watch", {}).get("kind")
        for event in events.items
        if isinstance(event.payload, dict)
    ]
    assert "hand_off_unlinked" not in kinds
    assert kinds.count("hand_off_linked") == 1
    assert _labels(db_uri, omni_id, second.id)[HAND_OFF_TASK_LABEL] == (
        f"{builder_id}:{receiver.id}"
    )
