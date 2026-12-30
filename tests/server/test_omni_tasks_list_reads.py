"""The Tasks list reads a chat or thread its hand-off rows share once, not once a row.

An Omni chat hands many tasks to one agent's thread, so over a remote database each row
re-reading the same pages made the list take seconds.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents.hand_offs import ASKED_BY_LABEL
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.statements import recorded_statements
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401 -- shared fixture
)
from tests.server.test_omni_agent_sessions import _agent_project
from tests.server.test_omni_failure_watch import _first_stage, _say
from tests.server.test_omni_hand_off_link import _acknowledge, _boards, _record, _watch

#: Statements a row's own reads can take: its delivery record and the like, never a page.
_PER_ROW_STATEMENTS = 4


def _hand_offs(db_uri: str, omni_id: str, builder_id: str, chat: Any, thread: Any, count: int):
    """*count* tasks the chat handed to the thread; every third one never acknowledged."""
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    senders = []
    for i in range(count):
        sender = _record(db_uri, omni_id, chat.id, thread.id, builder_id, f"Task {i}")
        senders.append(sender)
        if i % 3 == 0:
            continue
        receiver = tickets.create_ticket(
            builder_id,
            title=f"Task {i}",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, builder_id),
            labels=[{"key": ASKED_BY_LABEL, "value": chat.id}],
        )
        _acknowledge(conversations, chat.id, thread.id, sender.number, receiver.number)
        _say(conversations, thread.id, "assistant")
    return senders


def _statements(factory: Any, db_uri: str, **scope: Any) -> tuple[int, list[dict[str, Any]]]:
    with recorded_statements(db_uri) as statements:
        rows = list_tasks(factory, ALICE, show="mine", done_days=365, **scope)["data"]
    return len([s for s in statements if not s.startswith("PRAGMA")]), rows


@pytest.mark.asyncio
async def test_hand_offs_sharing_a_chat_read_it_once(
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
    # A long chat: each row reading its pages again is what made the list slow.
    for _ in range(150):
        _say(conversations, chat.id, "user")
        _say(conversations, chat.id, "assistant")
    scopes = ({}, {"project_id": omni_id})
    counts: list[list[int]] = []
    linked_counts: list[list[int]] = []
    for _ in range(2):
        senders = _hand_offs(db_uri, omni_id, builder_id, chat, thread, 6)
        await _watch(factory, db_uri, senders[-1].created_at + 60).check_once()
        counts.append([])
        linked_counts.append([])
        for scope in scopes:
            statements, rows = _statements(factory, db_uri, **scope)
            counts[-1].append(statements)
            linked_counts[-1].append(
                sum(1 for row in rows if (row["hand_off"] or {}).get("their_task"))
            )
    # The acknowledged ones read as linked, so their rows take the receiver's shortcut.
    assert all(0 < few < many for few, many in zip(*linked_counts, strict=True)), linked_counts
    for scope, few, many in zip(scopes, *counts, strict=True):
        # Six more hand-off rows and their four receivers cost a few statements each.
        assert many - few <= 10 * _PER_ROW_STATEMENTS, (scope, few, many)


@pytest.mark.asyncio
async def test_hand_off_rows_read_their_chat_items_in_one_batch(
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
    point_reads = []
    for _ in range(2):
        senders = _hand_offs(db_uri, omni_id, builder_id, chat, thread, 6)
        await _watch(factory, db_uri, senders[-1].created_at + 60).check_once()
        with recorded_statements(db_uri) as statements:
            list_tasks(factory, ALICE, show="mine", done_days=365)
        # A whole item looked up by its id: the named and delivery records each row checks.
        point_reads.append(
            len(
                [
                    s
                    for s in statements
                    if s.startswith("SELECT conversation_items.workspace_id")
                    and "conversation_items.id = " in s
                ]
            )
        )
    assert point_reads[0] == point_reads[1], point_reads


#: Statements a board's own reads can take: its first-stage and worker link batches.
_PER_BOARD_STATEMENTS = 2


async def _boards_with_workers(client: Any, db_uri: str, count: int) -> None:
    """*count* agent boards, each with an open task its worker session is linked to."""
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    conversations = SqlAlchemyConversationStore(db_uri)
    for i in range(count):
        board = _agent_project(db_uri, name=f"Agent {uuid.uuid4().hex[:6]}", builtin=None)
        activated = await client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        ticket = tickets.create_ticket(
            board,
            title=f"Task {i}",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id=_first_stage(db_uri, board),
        )
        worker = conversations.create_conversation(
            title=f"Worker {i}", agent_id=IDENTITY_AGENT_ID, project_id=board
        )
        tickets.link_session(board, ticket.id, worker.id)


@pytest.mark.asyncio
async def test_more_boards_cost_only_their_own_link_reads(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    await _boards(client, db_uri)
    counts = []
    for added in (3, 6):
        await _boards_with_workers(client, db_uri, added)
        counts.append(_statements(factory, db_uri)[0])
    few, many = counts
    # The worker sessions, their access and each board's Lead are read for all boards at once.
    assert many - few <= 6 * _PER_BOARD_STATEMENTS, (few, many)
