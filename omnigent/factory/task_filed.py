"""Tells a board's readers at once when a task is filed or moves stage.

The Tasks list, tray and sidebar re-read their busy state on this, so a task an agent
files to start now shows up within a second instead of on their next poll. Each reader
gets only ids: what they see is still decided by their own board read, so a non-reader
learns nothing and a reader learns no more than they could already read.
"""

from __future__ import annotations

import contextvars
import logging
import queue
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from omnigent.factory.asks import ASK_MEMBERS_MAX
from omnigent.server.auth import LEVEL_READ, level_satisfies

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime, TicketActivityChange

_logger = logging.getLogger(__name__)

#: Notices waiting for delivery. A full queue drops the notice: readers poll as the fallback,
#: and a writer must never wait on delivery.
DELIVERY_QUEUE_MAX = 256

#: One worker, so readers hear of changes in the order the writes committed. The member
#: lookup runs here, not on the writer's thread.
_jobs: queue.Queue[Callable[[], None]] = queue.Queue(maxsize=DELIVERY_QUEUE_MAX)
_worker_lock = threading.Lock()
_worker: threading.Thread | None = None

#: The attribute on a factory holding its current stop function. It lives on the factory, not in
#: a module map, so a factory that is dropped isn't kept alive by its own listener's remover.
_STOP_ATTRIBUTE = "_task_filed_stop"


def is_task_news(change: TicketActivityChange) -> bool:
    """Whether the write filed a task or moved one to another stage."""
    return any(
        event.kind == "created" or (event.kind == "updated" and "stage" in event.payload)
        for event in change.events
    )


def drain() -> None:
    """Wait until every delivery queued so far has run. For tests."""
    _jobs.join()


def install_task_filed(
    factory: FactoryRuntime,
    *,
    announce: Callable[[str | None, str, str], None] | None,
    forget_busy: Callable[[str, bool], None] | None,
) -> Callable[[], None]:
    """Listen for task filings and stage moves on *factory*; returns a function that stops it.

    Installing again on the same factory replaces the earlier listener, so each app built on
    it adds one rather than stacking another.

    :param announce: Called as ``(reader, project_id, ticket_id)`` for each reader who may
        read the board, on the delivery thread.
    :param forget_busy: Called with the board's id and whether the write filed a task, on
        the writer's thread, so the next busy read for that board scans it again.
    """
    previous = getattr(factory, _STOP_ATTRIBUTE, None)
    if previous is not None:
        previous()

    def listener(change: TicketActivityChange) -> None:
        if not is_task_news(change):
            return
        if forget_busy is not None:
            filed = any(event.kind == "created" for event in change.events)
            forget_busy(change.project_id, filed)
        if announce is not None:
            _submit(
                contextvars.copy_context().run,
                _deliver,
                factory,
                change.project_id,
                change.ticket_id,
                announce,
            )

    stop = factory.on_ticket_events(listener)
    setattr(factory, _STOP_ATTRIBUTE, stop)
    return stop


def _submit(run: Callable[..., None], *args: object) -> None:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_work, name="task-filed", daemon=True)
            _worker.start()
    try:
        _jobs.put_nowait(lambda: run(*args))
    except queue.Full:
        _logger.warning("Task-filed notices are backed up; readers will catch up on their poll")


def _work() -> None:
    while True:
        job = _jobs.get()
        try:
            job()
        except Exception:
            _logger.warning("A task-filed notice failed", exc_info=True)
        finally:
            _jobs.task_done()


def _deliver(
    factory: FactoryRuntime,
    project_id: str,
    ticket_id: str,
    announce: Callable[[str | None, str, str], None],
) -> None:
    try:
        project = factory.project(project_id, refresh_gate=False)
        if project is None or not factory.project_active(project):
            return
        members, complete = factory.project_members_with_completeness(
            project, limit=ASK_MEMBERS_MAX
        )
    except Exception:
        _logger.warning("Couldn't find the readers of a task that was filed", exc_info=True)
        return
    if not complete:
        # Readers past the cap aren't told now; their poll still shows the change.
        _logger.debug("Task-filed notices reached only the first %d members", ASK_MEMBERS_MAX)
    # Without an owner the project is single-user, and its readers share one channel.
    readers: list[str | None] = [] if project.user_id is not None else [None]
    readers.extend(
        user_id for user_id, level in members.items() if level_satisfies(level, LEVEL_READ)
    )
    for reader in readers:
        try:
            announce(reader, project_id, ticket_id)
        except Exception:
            _logger.warning("A task-filed notice failed for one reader", exc_info=True)
