"""Deliver transcript items another server instance stored to this instance's live streams.

:mod:`omnigent.runtime.session_stream` is in-process: an item reaches a stream only when
the instance that stores it also holds that stream. A native harness's forwarder posts each
transcript item to whichever instance its request reaches, so when several instances serve
one database (more than one app instance, or old and new ones overlapping in a rolling
restart) the item is stored but the page's stream never shows it until a reload.

While a session has a live stream here, one tail per session reads the items stored after
the stream opened and publishes those this instance didn't. An item is held for one read
before it is published, so an item stored here is published by its own request first and the
tail skips it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from omnigent.db.workspace_cache import WorkspaceScopedCache
from omnigent.errors import StaleCursorError

if TYPE_CHECKING:
    from omnigent.entities.conversation import ConversationItem
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: Seconds between store reads, so another instance's item shows within about two of them.
TAIL_INTERVAL_S = 1.0
#: Items read per store page.
_PAGE_LIMIT = 200
#: Item ids remembered per session as already published here.
_PUBLISHED_IDS_LIMIT = 1024


@dataclass
class _Tail:
    viewers: int = 0
    published: OrderedDict[str, None] = field(default_factory=OrderedDict)
    task: asyncio.Task[None] | None = None

    def remember(self, item_id: str) -> None:
        self.published[item_id] = None
        self.published.move_to_end(item_id)
        while len(self.published) > _PUBLISHED_IDS_LIMIT:
            self.published.popitem(last=False)


_lock = threading.Lock()
_tails: WorkspaceScopedCache[str, _Tail] = WorkspaceScopedCache()


def _published_item_id(event: Mapping[str, Any]) -> str | None:
    event_type = event.get("type")
    if event_type == "response.output_item.done":
        item = event.get("item")
        item_id = item.get("id") if isinstance(item, Mapping) else None
    elif event_type == "session.input.consumed":
        item_id = event.get("item_id")
    else:
        return None
    return item_id if isinstance(item_id, str) else None


def observe_published(conversation_id: str, event: Mapping[str, Any]) -> None:
    """
    Record an item this instance published, so its tail won't publish it again.

    :param conversation_id: The conversation the event was published to.
    :param event: The published stream event.
    """
    item_id = _published_item_id(event)
    if item_id is None:
        return
    with _lock:
        tail = _tails.get(conversation_id)
        if tail is not None:
            tail.remember(item_id)


async def _newest_item_id(store: ConversationStore, conversation_id: str) -> str | None:
    page = await asyncio.to_thread(store.list_items, conversation_id, limit=1, order="desc")
    return page.data[0].id if page.data else None


async def _run_tail(
    conversation_id: str,
    tail: _Tail,
    store: ConversationStore,
    publish_item: Callable[[str, ConversationItem], None],
    interval_s: float,
) -> None:
    cursor: str | None = None
    placed = False
    held: list[ConversationItem] = []
    while True:
        try:
            if not placed:
                # Items stored before the stream opened are in the page's snapshot.
                cursor = await _newest_item_id(store, conversation_id)
                placed = True
            await asyncio.sleep(interval_s)
            with _lock:
                due = [item for item in held if item.id not in tail.published]
                for item in due:
                    tail.remember(item.id)
            for item in due:
                publish_item(conversation_id, item)
            held = []
            while True:
                page = await asyncio.to_thread(
                    store.list_items, conversation_id, limit=_PAGE_LIMIT, after=cursor
                )
                if page.data:
                    cursor = page.data[-1].id
                with _lock:
                    held.extend(item for item in page.data if item.id not in tail.published)
                if not page.has_more:
                    break
        except StaleCursorError:
            # The cursor item was removed (e.g. a rewind); resume after the newest item.
            placed = False
        except Exception:
            _logger.warning(
                "session stream tail read failed for %s", conversation_id, exc_info=True
            )
            if not placed:
                await asyncio.sleep(interval_s)


@contextlib.asynccontextmanager
async def tailing(
    conversation_id: str,
    store: ConversationStore,
    publish_item: Callable[[str, ConversationItem], None],
    *,
    interval_s: float = TAIL_INTERVAL_S,
) -> AsyncIterator[None]:
    """
    Keep the session's store tail running while the caller holds a live stream.

    :param conversation_id: The streamed conversation, e.g. ``"conv_abc123"``.
    :param store: The conversation store every instance shares.
    :param publish_item: Publishes one stored item to this instance's streams.
    :param interval_s: Seconds between store reads.
    """
    with _lock:
        tail = _tails.setdefault(conversation_id, _Tail())
        tail.viewers += 1
        if tail.task is None:
            tail.task = asyncio.create_task(
                _run_tail(conversation_id, tail, store, publish_item, interval_s),
                name=f"session-stream-tail:{conversation_id}",
            )
    try:
        yield
    finally:
        task: asyncio.Task[None] | None = None
        with _lock:
            tail.viewers -= 1
            if tail.viewers == 0:
                task, tail.task = tail.task, None
                if _tails.get(conversation_id) is tail:
                    _tails.pop(conversation_id, None)
        if task is not None:
            task.cancel()
