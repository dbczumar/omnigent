"""A person names which of an agent's tasks their handed-off task became, and the link holds.

A hand-off sent before the server kept a record of its delivery has no proof the agent's board
labels could link from. The person's word, taken in their own chat, is recorded in that chat and
is the proof instead: the task then follows the agent's task like any linked hand-off.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.stall import HANDED_OFF_LABEL, WAITING_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, Ticket
from omnigent.omni_agents.guidance import HAND_OFF_LINK_TOOL_NAME
from omnigent.omni_agents.hand_off_link import HAND_OFF_TASK_LABEL, linked_receiver
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL, HAND_OFF_THREAD_LABEL
from omnigent.omni_agents.tools import OmniTaskTools
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _as, _call
from tests.server.test_omni_agent_list import _acting_as
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_failure_watch import _first_stage
from tests.server.test_omni_hand_off_link import _boards, _labels, _stages, _watch

pytestmark = pytest.mark.asyncio


@contextmanager
def _omni_tools(factory: Any) -> Iterator[None]:
    """Serve Omni's tools, as server startup does; these test apps skip startup."""
    stop = factory.register_tool_provider(OmniTaskTools(factory))
    try:
        yield
    finally:
        stop()


def _ticket(db_uri: str, project_id: str, title: str, labels: list[dict[str, str]]) -> Ticket:
    return SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        project_id,
        title=title,
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, project_id),
        labels=labels,
    )


def _undelivered_hand_off(db_uri: str, omni_id: str, builder_id: str) -> SimpleNamespace:
    """Alice's chat handed a task to Builder before deliveries were recorded; Builder filed its
    own task for it under another title and never said so in the chat."""
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="Omni", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
    )
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, chat.id, LEVEL_OWNER)
    thread = conversations.create_conversation(
        title="Builder", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    with patch("omnigent.factory.ticket_store.now_epoch", return_value=int(time.time()) - 3600):
        earlier = _ticket(db_uri, builder_id, "Earlier work", [])
    sender = _ticket(
        db_uri,
        omni_id,
        "Audit the docs for accessibility",
        [
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": WAITING_LABEL, "value": "on Builder, which does it"},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )
    receiver = _ticket(db_uri, builder_id, "Accessibility audit of the docs site", [])
    return SimpleNamespace(
        chat=chat,
        thread=thread,
        sender=sender,
        receiver=receiver,
        earlier=earlier,
        headers=_acting_as(db_uri, chat.id, ALICE),
    )


async def test_a_task_the_person_names_links_and_follows_it_without_a_delivery_record(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _undelivered_hand_off(db_uri, omni_id, builder_id)

    with _omni_tools(factory):
        failed, linked = await _call(
            client,
            hand.headers,
            HAND_OFF_LINK_TOOL_NAME,
            task=f"T-{hand.sender.number}",
            their_task=f"T-{hand.receiver.number}",
        )

    assert not failed, linked
    assert linked["summary"] == f"T-{hand.sender.number} is Builder's T-{hand.receiver.number}."
    target = f"{builder_id}:{hand.receiver.id}"
    for minutes in (10, 20):
        await _watch(factory, db_uri, hand.sender.created_at + minutes * 60).check_once()
        assert _labels(db_uri, omni_id, hand.sender.id)[HAND_OFF_TASK_LABEL] == target
    with patch(
        "omnigent.factory.global_tasks.now_epoch", return_value=hand.sender.created_at + 1200
    ):
        listed = list_tasks(factory, ALICE, project_id=omni_id)["data"]
    row = next(entry for entry in listed if entry["id"] == hand.sender.id)
    assert row["hand_off"]["their_task"] == f"T-{hand.receiver.number}"

    done = next(stage for stage in _stages(db_uri, builder_id).stages if stage.is_complete)
    SqlAlchemyProjectTicketStore(db_uri).update_ticket(
        builder_id, hand.receiver.id, actor=EventActor(user_id=ALICE), stage_id=done.id
    )
    await _watch(factory, db_uri, hand.sender.created_at + 1800).check_once()
    closed = SqlAlchemyProjectTicketStore(db_uri).get_ticket(omni_id, hand.sender.id)
    assert closed is not None
    assert next(s for s in _stages(db_uri, omni_id).stages if s.id == closed.stage_id).is_complete


async def test_a_link_label_written_on_the_board_without_the_persons_word_does_not_hold(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _undelivered_hand_off(db_uri, omni_id, builder_id)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    labels = [*hand.sender.labels]
    labels.append({"key": HAND_OFF_TASK_LABEL, "value": f"{builder_id}:{hand.receiver.id}"})
    tickets.update_ticket(omni_id, hand.sender.id, actor=EventActor(user_id=ALICE), labels=labels)

    await _watch(factory, db_uri, hand.sender.created_at + 600).check_once()

    forged = tickets.get_ticket(omni_id, hand.sender.id)
    assert forged is not None and linked_receiver(factory, forged) is None


async def test_the_link_is_refused_without_the_persons_own_word_or_a_fitting_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, builder_id = await _boards(client, db_uri)
    hand = _undelivered_hand_off(db_uri, omni_id, builder_id)
    task = f"T-{hand.sender.number}"

    async def refusal(headers: dict[str, str], their_task: str, **extra: str) -> str:
        with _omni_tools(client._transport.app.state.factory):
            failed, text = await _call(
                client,
                headers,
                HAND_OFF_LINK_TOOL_NAME,
                parse_json=False,
                task=extra.get("task", task),
                their_task=their_task,
            )
        assert failed, text
        return text

    theirs = f"T-{hand.receiver.number}"
    # A team session runs as the owner, but it isn't the person saying so.
    team = _session(db_uri, omni_id, ALICE, role=True)
    assert "own chat" in await refusal(team, theirs)
    # Nor is a turn someone else started in the person's chat.
    _as(db_uri, hand.headers, "bob@example.com")
    assert "own chat" in await refusal(hand.headers, theirs)
    _as(db_uri, hand.headers, ALICE)
    assert "has no T-99" in await refusal(hand.headers, "T-99")
    assert "filed before" in await refusal(hand.headers, f"T-{hand.earlier.number}")
    # A task the chat never handed off.
    own = _ticket(db_uri, omni_id, "Something of Omni's own", [])
    assert "isn't a task" in await refusal(hand.headers, theirs, task=f"T-{own.number}")
    # A task handed off from a chat on another board.
    elsewhere = SqlAlchemyConversationStore(db_uri).create_conversation(
        title="Elsewhere", agent_id=IDENTITY_AGENT_ID, project_id=builder_id
    )
    stray = _ticket(
        db_uri,
        omni_id,
        "Handed off from elsewhere",
        [
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": HAND_OFF_CHAT_LABEL, "value": elsewhere.id},
            {"key": HAND_OFF_THREAD_LABEL, "value": hand.thread.id},
        ],
    )
    assert "someone else's chat" in await refusal(hand.headers, theirs, task=f"T-{stray.number}")
    unlinked = SqlAlchemyProjectTicketStore(db_uri).get_ticket(omni_id, hand.sender.id)
    assert unlinked is not None and HAND_OFF_TASK_LABEL not in {
        label["key"] for label in unlinked.labels
    }
