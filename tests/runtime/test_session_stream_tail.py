"""The session stream's store tail publishes items another instance stored, once each."""

from __future__ import annotations

import asyncio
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
        (expected,) = store.append(conv.id, [_call("call_1")])
        session_stream_tail.expect_local_publish(conv.id, [expected.id])
        (other,) = store.append(conv.id, [_call("call_2")])
        await published.wait_for(1)
        await _settle()
    assert [item.id for item in published.items] == [other.id]


class _Statuses:
    """This instance's status cache, plus the edges the tail applied to it."""

    def __init__(self) -> None:
        self.local: dict[str, str] = {}
        self.applied: list[str] = []

    def apply(self, conversation_id: str, status: str) -> None:
        self.applied.append(status)
        self.local[conversation_id] = status
        # Publishing goes through the stream, which reports the status edge back.
        session_stream_tail.observe_published(
            conversation_id, {"type": "session.status", "status": status}
        )

    def sync(self, store: SqlAlchemyConversationStore) -> session_stream_tail.StatusSync:
        return session_stream_tail.StatusSync(
            read_stored=store.get_session_live_status,
            read_local=self.local.get,
            apply=self.apply,
        )

    async def wait_for(self, count: int) -> None:
        async with asyncio.timeout(5):
            while len(self.applied) < count:
                await asyncio.sleep(_INTERVAL_S)


async def test_a_status_stored_elsewhere_is_applied_once(
    store: SqlAlchemyConversationStore,
) -> None:
    conv = store.create_conversation(kind="default", title="t")
    statuses = _Statuses()
    async with session_stream_tail.tailing(
        conv.id, store, _Published(), interval_s=_INTERVAL_S, status_sync=statuses.sync(store)
    ):
        await _settle()
        store.set_session_live_status(conv.id, "running")
        await statuses.wait_for(1)
        await _settle()
        store.set_session_live_status(conv.id, "idle")
        await statuses.wait_for(2)
        await _settle()
    assert statuses.applied == ["running", "idle"]


async def test_a_status_matching_this_instance_is_left_alone(
    store: SqlAlchemyConversationStore,
) -> None:
    conv = store.create_conversation(kind="default", title="t")
    store.set_session_live_status(conv.id, "idle")
    statuses = _Statuses()
    async with session_stream_tail.tailing(
        conv.id, store, _Published(), interval_s=_INTERVAL_S, status_sync=statuses.sync(store)
    ):
        await _settle()
    assert statuses.applied == []


async def test_a_status_edge_taken_here_holds_off_the_stored_one(
    store: SqlAlchemyConversationStore,
) -> None:
    """The stored row lags this instance's own edge until its write lands."""
    conv = store.create_conversation(kind="default", title="t")
    store.set_session_live_status(conv.id, "idle")
    statuses = _Statuses()
    async with session_stream_tail.tailing(
        conv.id, store, _Published(), interval_s=_INTERVAL_S, status_sync=statuses.sync(store)
    ):
        statuses.local[conv.id] = "running"
        for _ in range(10):
            session_stream_tail.observe_published(
                conv.id, {"type": "session.status", "status": "running"}
            )
            await asyncio.sleep(_INTERVAL_S / 2)
        assert statuses.applied == []
        # Had the write been lost, the stored status wins once this instance is quiet.
        await statuses.wait_for(1)
    assert statuses.applied == ["idle"]
