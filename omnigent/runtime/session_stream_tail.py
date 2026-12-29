"""Deliver transcript items another server instance stored to this instance's live streams.

:mod:`omnigent.runtime.session_stream` is in-process: an item reaches a stream only when
the instance that stores it also holds that stream. A native harness's forwarder posts each
transcript item to whichever instance its request reaches, so when several instances serve
one database (more than one app instance, or old and new ones overlapping in a rolling
restart) the item is stored but the page's stream never shows it until a reload.

While a session has a live stream here, one tail per session reads the items stored after
the stream opened and publishes those this instance didn't. An item is held for one read
before it is published, so an item stored here is published by its own request first and the
tail skips it; should that request publish only after the tail did, its copy is dropped. A
request that publishes after slower work names its items as soon as they are stored
(:func:`expect_local_publish`).

Status edges travel the same way: a forwarder's status post reaches one instance, which
publishes it there and stores it on the session's row. With a :class:`StatusSync`, the tail
reads that row too and applies a stored status that differs from this instance's own, once
this instance has published none of its own for a moment (its own write may still be
landing).

Items stored in place of earlier ones keep their position, so the tail doesn't deliver
them, nor items another instance stores while it re-places a cursor a rewind removed; the
page shows both on its next reconcile.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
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
#: Item ids remembered per session, both those published here and those the tail sent.
_PUBLISHED_IDS_LIMIT = 1024
#: Store reads a status published here waits out before the stored one may replace it.
_LOCAL_STATUS_QUIET_READS = 2


@dataclass(frozen=True)
class StatusSync:
    """How the tail keeps this instance's session status in step with the stored one."""

    #: The status stored for the session, e.g. ``"running"``; ``None`` when none is.
    read_stored: Callable[[str], str | None]
    #: This instance's status for the session; ``None`` when it has seen none.
    read_local: Callable[[str], str | None]
    #: Applies a status another instance stored to this instance and its streams.
    apply: Callable[[str, str], None]


def _remember(ids: OrderedDict[str, None], item_id: str) -> None:
    ids[item_id] = None
    ids.move_to_end(item_id)
    while len(ids) > _PUBLISHED_IDS_LIMIT:
        ids.popitem(last=False)


@dataclass
class _Tail:
    viewers: int = 0
    # Published here by the request that stored the item.
    published: OrderedDict[str, None] = field(default_factory=OrderedDict)
    # Published by the tail.
    sent: OrderedDict[str, None] = field(default_factory=OrderedDict)
    task: asyncio.Task[None] | None = None
    # When this instance last published a status of its own (``time.monotonic``).
    local_status_at: float = float("-inf")
    failed_status: str | None = None

    def seen(self, item_id: str) -> bool:
        return item_id in self.published or item_id in self.sent


_lock = threading.Lock()
_tails: WorkspaceScopedCache[str, _Tail] = WorkspaceScopedCache()
# The item the tail is publishing in this context, so its own publish isn't dropped.
_tail_publishing: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "session_stream_tail_publishing", default=None
)
# Set while the tail applies a stored status, so that publish doesn't count as local.
_tail_applying_status: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "session_stream_tail_applying_status", default=False
)


def _published_item_id(event: Mapping[str, Any]) -> str | None:
    event_type = event.get("type")
    if event_type == "response.output_item.done":
        item = event.get("item")
        item_id = item.get("id") if isinstance(item, Mapping) else None
    elif event_type == "session.input.consumed":
        data = event.get("data")
        item_id = data.get("item_id") if isinstance(data, Mapping) else None
    else:
        return None
    return item_id if isinstance(item_id, str) else None


def observe_published(conversation_id: str, event: Mapping[str, Any]) -> bool:
    """
    Record an item this instance publishes, so its tail won't publish it again.

    :param conversation_id: The conversation the event is published to.
    :param event: The stream event being published.
    :returns: Whether the tail already published the item, so this copy should be dropped.
    """
    if event.get("type") == "session.status":
        if not _tail_applying_status.get():
            with _lock:
                tail = _tails.get(conversation_id)
                if tail is not None:
                    tail.local_status_at = time.monotonic()
        return False
    item_id = _published_item_id(event)
    if item_id is None or _tail_publishing.get() == item_id:
        return False
    with _lock:
        tail = _tails.get(conversation_id)
        if tail is None:
            return False
        if item_id in tail.sent:
            return True
        _remember(tail.published, item_id)
        return False


def expect_local_publish(conversation_id: str, item_ids: Iterable[str]) -> None:
    """
    Keep the tail from publishing items this instance just stored and will publish itself.

    For a request that publishes only after other awaits, which may outlast the tail's
    one-read hold. A user message mirror needs it: its own receipt names the queued entry it
    settles, which only this instance's queue knows.

    :param conversation_id: The conversation being stored to, e.g. ``"conv_abc123"``.
    :param item_ids: Ids of the newly stored items, named before the request's next await.
    """
    with _lock:
        tail = _tails.get(conversation_id)
        if tail is None:
            return
        for item_id in item_ids:
            _remember(tail.published, item_id)


async def _newest_item_id(store: ConversationStore, conversation_id: str) -> str | None:
    page = await asyncio.to_thread(store.list_items, conversation_id, limit=1, order="desc")
    return page.data[0].id if page.data else None


async def _sync_status(
    conversation_id: str, tail: _Tail, status_sync: StatusSync, interval_s: float
) -> None:
    stored = await asyncio.to_thread(status_sync.read_stored, conversation_id)
    if stored is None or stored == (status_sync.read_local(conversation_id) or "idle"):
        return
    with _lock:
        local_at = tail.local_status_at
    if time.monotonic() - local_at < _LOCAL_STATUS_QUIET_READS * interval_s:
        return
    if tail.failed_status == stored:
        return
    token = _tail_applying_status.set(True)
    try:
        status_sync.apply(conversation_id, stored)
    except Exception:
        # Remembered so a status that can't be applied is logged once, not every read.
        tail.failed_status = stored
        _logger.warning(
            "session stream tail could not apply status %r to %s",
            stored,
            conversation_id,
            exc_info=True,
        )
    else:
        tail.failed_status = None
    finally:
        _tail_applying_status.reset(token)


async def _run_tail(
    conversation_id: str,
    tail: _Tail,
    store: ConversationStore,
    publish_item: Callable[[str, ConversationItem], None],
    interval_s: float,
    status_sync: StatusSync | None = None,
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
                due = [item for item in held if not tail.seen(item.id)]
                for item in due:
                    _remember(tail.sent, item.id)
            for item in due:
                token = _tail_publishing.set(item.id)
                try:
                    publish_item(conversation_id, item)
                except Exception:
                    # Marked sent above: let one bad item cost only itself.
                    _logger.warning(
                        "session stream tail could not publish %s", item.id, exc_info=True
                    )
                finally:
                    _tail_publishing.reset(token)
            held = []
            while True:
                page = await asyncio.to_thread(
                    store.list_items, conversation_id, limit=_PAGE_LIMIT, after=cursor
                )
                if page.data:
                    cursor = page.data[-1].id
                with _lock:
                    held.extend(item for item in page.data if not tail.seen(item.id))
                if not page.has_more:
                    break
            if status_sync is not None:
                await _sync_status(conversation_id, tail, status_sync, interval_s)
        except StaleCursorError:
            # A rewind removed the cursor item; resume after the newest item.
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
    status_sync: StatusSync | None = None,
) -> AsyncIterator[None]:
    """
    Keep the session's store tail running while the caller holds a live stream.

    :param conversation_id: The streamed conversation, e.g. ``"conv_abc123"``.
    :param store: The conversation store every instance shares.
    :param publish_item: Publishes one stored item to this instance's streams.
    :param interval_s: Seconds between store reads.
    :param status_sync: Also keeps the session's status in step with the stored one.
    """
    with _lock:
        tail = _tails.setdefault(conversation_id, _Tail())
        tail.viewers += 1
        if tail.task is None:
            tail.task = asyncio.create_task(
                _run_tail(conversation_id, tail, store, publish_item, interval_s, status_sync),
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
