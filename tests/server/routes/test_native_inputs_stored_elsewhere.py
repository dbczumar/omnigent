"""A native prompt another instance stored reaches this instance's streams as one bubble.

A web send queues its pending entry on the instance that took it. The transcript mirror of
that send, or of a prompt typed in the terminal, may be stored by another instance, which
finds no entry to drain. The stream's store tail brings the mirror back here; it must name
this instance's entry when the mirror is a queued send, and settle nothing otherwise.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

from omnigent.entities.conversation import Conversation, MessageData, NewConversationItem
from omnigent.runtime import pending_inputs, session_stream, session_stream_tail
from omnigent.server.routes._sessions import orchestration
from omnigent.server.routes._sessions.helpers import _publish_item_stored_elsewhere
from omnigent.server.schemas import SessionEventInput
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_INTERVAL_S = 0.02


@pytest.fixture(autouse=True)
def _fresh_queue() -> Iterator[None]:
    pending_inputs.reset_for_tests()
    yield
    pending_inputs.reset_for_tests()


def _text(text: str) -> list[dict[str, Any]]:
    return [{"type": "input_text", "text": text}]


def _mirror(text: str) -> NewConversationItem:
    return NewConversationItem(
        type="message",
        response_id="resp_native",
        data=MessageData(role="user", content=_text(text)),
    )


@contextlib.asynccontextmanager
async def _page(
    store: SqlAlchemyConversationStore,
    conv: Conversation,
    done: list[str] | None = None,
) -> AsyncIterator[list[dict[str, Any]]]:
    """A live stream on this instance with the store tail it opens, collecting receipts.

    Ids of completed output items go to *done* when given.
    """
    receipts: list[dict[str, Any]] = []
    subscribed = asyncio.Event()

    async def read() -> None:
        stream = session_stream.subscribe(conv.id, ready_event={"type": "ready"})
        async with contextlib.aclosing(stream):
            async for event in stream:
                if event.get("type") == "ready":
                    subscribed.set()
                elif event.get("type") == "session.input.consumed":
                    receipts.append(event["data"])
                elif event.get("type") == "response.output_item.done" and done is not None:
                    done.append(event["item"]["id"])

    reader = asyncio.create_task(read())
    try:
        async with session_stream_tail.tailing(
            conv.id, store, _publish_item_stored_elsewhere, interval_s=_INTERVAL_S
        ):
            async with asyncio.timeout(5):
                await subscribed.wait()
            # The tail places its cursor before anything else is stored.
            await asyncio.sleep(_INTERVAL_S * 8)
            yield receipts
            await asyncio.sleep(_INTERVAL_S * 8)
    finally:
        reader.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader


async def _wait_for(receipts: list[dict[str, Any]], count: int) -> None:
    async with asyncio.timeout(5):
        while len(receipts) < count:
            await asyncio.sleep(_INTERVAL_S)


def _queued_ids(conv: Conversation) -> list[str]:
    return [row["pending_id"] for row in pending_inputs.snapshot_for(conv.id)]


async def test_a_send_queued_here_and_mirrored_elsewhere_settles_its_own_entry(
    db_uri: str,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    conv = store.create_conversation(title="Native")
    older = pending_inputs.record(conv.id, _text("still on its way"))
    sent = pending_inputs.record(conv.id, _text("hello there"))
    async with _page(store, conv) as receipts:
        (stored,) = store.append(conv.id, [_mirror("hello there")])
        await _wait_for(receipts, 1)
    assert [(r["item_id"], r["cleared_pending_id"]) for r in receipts] == [(stored.id, sent)]
    # The entry the match jumped over is still queued, not settled or lost.
    assert _queued_ids(conv) == [older]


async def test_a_prompt_typed_in_the_terminal_settles_nothing_here(db_uri: str) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    conv = store.create_conversation(title="Native")
    queued = pending_inputs.record(conv.id, _text("queued from the web"))
    async with _page(store, conv) as receipts:
        (stored,) = store.append(conv.id, [_mirror("typed in the terminal")])
        await _wait_for(receipts, 1)
    assert [(r["item_id"], r["cleared_pending_id"]) for r in receipts] == [(stored.id, None)]
    assert receipts[0]["data"]["content"] == _text("typed in the terminal")
    assert _queued_ids(conv) == [queued]


async def test_a_send_queued_and_mirrored_here_is_received_once(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow_title_seed(*_args: object) -> None:
        # Work between the append and the publish that outlasts the tail's hold.
        await asyncio.sleep(_INTERVAL_S * 10)

    monkeypatch.setattr(orchestration, "_seed_missing_title_from_user_message", slow_title_seed)
    store = SqlAlchemyConversationStore(db_uri)
    conv = store.create_conversation(title="Native")
    sent = pending_inputs.record(conv.id, _text("hello there"))
    body = SessionEventInput(
        type="external_conversation_item",
        data={
            "source_id": "native-record-1",
            "item_type": "message",
            "item_data": {"role": "user", "content": _text("hello there")},
            "response_id": "resp_native",
        },
    )
    async with _page(store, conv) as receipts:
        item_id = await orchestration._persist_external_conversation_item(
            conv.id, conv, body, store
        )
        await _wait_for(receipts, 1)
    assert [(r["item_id"], r["cleared_pending_id"]) for r in receipts] == [(item_id, sent)]
    assert _queued_ids(conv) == []


async def test_an_item_another_instance_stored_first_still_reaches_this_page(
    db_uri: str,
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    conv = store.create_conversation(title="Native")
    body = SessionEventInput(
        type="external_conversation_item",
        data={
            "source_id": "native-call-1",
            "item_type": "function_call",
            "item_data": {"name": "bash", "call_id": "call_1", "arguments": "{}", "agent": "a"},
            "response_id": "resp_native",
        },
    )
    done: list[str] = []
    async with _page(store, conv, done):
        # Another instance stores the call; the forwarder's retry lands here as a duplicate.
        (stored,) = store.append(
            conv.id, [orchestration._new_external_conversation_item(conv.id, body)]
        )
        await orchestration._persist_external_conversation_item(conv.id, conv, body, store)
        async with asyncio.timeout(5):
            while not done:
                await asyncio.sleep(_INTERVAL_S)
    assert done == [stored.id]
