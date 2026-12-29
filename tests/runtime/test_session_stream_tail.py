"""The session stream's store tail publishes items another instance stored, once each."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnigent.entities.conversation import (
    ConversationItem,
    FunctionCallData,
    NewConversationItem,
)
from omnigent.runtime import session_stream_tail
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_INTERVAL_S = 0.02


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqlAlchemyConversationStore]:
    yield SqlAlchemyConversationStore(f"sqlite:///{tmp_path / 'test.db'}")


def _call(call_id: str) -> NewConversationItem:
    return NewConversationItem(
        type="function_call",
        response_id="resp_1",
        data=FunctionCallData(agent="claude", name="Bash", arguments="{}", call_id=call_id),
    )


class _Published:
    def __init__(self) -> None:
        self.items: list[ConversationItem] = []

    def __call__(self, conversation_id: str, item: ConversationItem) -> None:
        self.items.append(item)

    async def wait_for(self, count: int) -> None:
        async with asyncio.timeout(5):
            while len(self.items) < count:
                await asyncio.sleep(_INTERVAL_S)


async def _settle() -> None:
    await asyncio.sleep(_INTERVAL_S * 8)


async def test_an_item_stored_elsewhere_is_published_once(
    store: SqlAlchemyConversationStore,
) -> None:
    conv = store.create_conversation(kind="default", title="t")
    store.append(conv.id, [_call("call_before")])
    published = _Published()
    async with session_stream_tail.tailing(conv.id, store, published, interval_s=_INTERVAL_S):
        await _settle()
        (stored,) = store.append(conv.id, [_call("call_1")])
        await published.wait_for(1)
        await _settle()
    assert [item.id for item in published.items] == [stored.id]


async def test_an_item_published_here_is_not_published_again(
    store: SqlAlchemyConversationStore,
) -> None:
    conv = store.create_conversation(kind="default", title="t")
    published = _Published()
    async with session_stream_tail.tailing(conv.id, store, published, interval_s=_INTERVAL_S):
        await _settle()
        local, remote = store.append(conv.id, [_call("call_local"), _call("call_remote")])
        session_stream_tail.observe_published(
            conv.id, {"type": "response.output_item.done", "item": {"id": local.id}}
        )
        await published.wait_for(1)
        await _settle()
    assert [item.id for item in published.items] == [remote.id]


async def test_viewers_share_one_tail_that_stops_with_the_last(
    store: SqlAlchemyConversationStore,
) -> None:
    conv = store.create_conversation(kind="default", title="t")
    published = _Published()
    async with session_stream_tail.tailing(conv.id, store, published, interval_s=_INTERVAL_S):
        async with session_stream_tail.tailing(conv.id, store, published, interval_s=_INTERVAL_S):
            await _settle()
            store.append(conv.id, [_call("call_1")])
            await published.wait_for(1)
        store.append(conv.id, [_call("call_2")])
        await published.wait_for(2)
    await _settle()
    store.append(conv.id, [_call("call_3")])
    await _settle()
    assert [item.data.call_id for item in published.items] == ["call_1", "call_2"]


async def test_a_late_local_publish_of_an_item_the_tail_sent_is_dropped(
    store: SqlAlchemyConversationStore,
) -> None:
    conv = store.create_conversation(kind="default", title="t")
    published = _Published()
    drops: list[bool] = []

    def publish_through_stream(conversation_id: str, item: ConversationItem) -> None:
        # The tail's own publish passes the same check a local publish does.
        event = {"type": "response.output_item.done", "item": {"id": item.id}}
        drops.append(session_stream_tail.observe_published(conversation_id, event))
        published(conversation_id, item)

    async with session_stream_tail.tailing(
        conv.id, store, publish_through_stream, interval_s=_INTERVAL_S
    ):
        await _settle()
        (stored,) = store.append(conv.id, [_call("call_1")])
        await published.wait_for(1)
        late = {"type": "response.output_item.done", "item": {"id": stored.id}}
        assert session_stream_tail.observe_published(conv.id, late) is True
    assert drops == [False]


def _receipt(item_id: str) -> dict[str, object]:
    return {"type": "session.input.consumed", "data": {"item_id": item_id}}


async def test_a_receipt_published_here_keeps_the_tail_off_its_item(
    store: SqlAlchemyConversationStore,
) -> None:
    conv = store.create_conversation(kind="default", title="t")
    published = _Published()
    async with session_stream_tail.tailing(conv.id, store, published, interval_s=_INTERVAL_S):
        await _settle()
        local, remote = store.append(conv.id, [_call("call_local"), _call("call_remote")])
        assert session_stream_tail.observe_published(conv.id, _receipt(local.id)) is False
        await published.wait_for(1)
        await _settle()
    assert [item.id for item in published.items] == [remote.id]


async def test_items_expected_here_are_left_to_their_own_request(
    store: SqlAlchemyConversationStore,
) -> None:
    conv = store.create_conversation(kind="default", title="t")
    published = _Published()
    async with session_stream_tail.tailing(conv.id, store, published, interval_s=_INTERVAL_S):
        await _settle()
        expected_id = uuid.uuid4().hex
        session_stream_tail.expect_local_publish(conv.id, [expected_id])
        store.append(conv.id, [_call("call_1").model_copy(update={"stable_id": expected_id})])
        (other,) = store.append(conv.id, [_call("call_2")])
        await published.wait_for(1)
        await _settle()
    assert [item.id for item in published.items] == [other.id]
