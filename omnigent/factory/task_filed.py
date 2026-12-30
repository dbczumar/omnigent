"""Tells a board's readers at once when a task is filed or moves stage.

The Tasks list, tray and sidebar re-read their busy state on this, so a task an agent
files to start now shows up within a second instead of on their next poll. Each reader
gets only ids: what they see is still decided by their own board read, so a non-reader
learns nothing and a reader learns no more than they could already read.
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from omnigent.factory.asks import ASK_MEMBERS_MAX
from omnigent.server.auth import LEVEL_READ

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime, TicketActivityChange

_logger = logging.getLogger(__name__)

#: One worker, so readers hear of changes in the order the writes committed. Writers never
#: wait on it: the member lookup runs here, not on the writer's thread.
_delivery = ThreadPoolExecutor(max_workers=1, thread_name_prefix="task-filed")


def is_task_news(change: TicketActivityChange) -> bool:
    """Whether the write filed a task or moved one to another stage."""
    return any(
        event.kind == "created" or (event.kind == "updated" and "stage" in event.payload)
        for event in change.events
    )


def drain() -> None:
    """Wait until every delivery queued so far has run. For tests."""
    _delivery.submit(lambda: None).result()


def install_task_filed(
    factory: FactoryRuntime,
    *,
    announce: Callable[[str | None, str, str], None] | None,
    forget_busy: Callable[[str], None] | None,
) -> Callable[[], None]:
    """Listen for task filings and stage moves on *factory*; returns a function that stops it.

    :param announce: Called as ``(reader, project_id, ticket_id)`` for each reader who may
        read the board, on the delivery thread.
    :param forget_busy: Called with the board's id on the writer's thread, so the next
        busy read for that board scans it again.
    """

    def listener(change: TicketActivityChange) -> None:
        if not is_task_news(change):
            return
        if forget_busy is not None:
            forget_busy(change.project_id)
        if announce is not None:
            _delivery.submit(
                contextvars.copy_context().run,
                _deliver,
                factory,
                change.project_id,
                change.ticket_id,
                announce,
            )

    return factory.on_ticket_events(listener)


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
        members, _complete = factory.project_members_with_completeness(
            project, limit=ASK_MEMBERS_MAX
        )
    except Exception:
        _logger.warning("Couldn't find the readers of a task that was filed", exc_info=True)
        return
    # Without an owner the project is single-user, and its readers share one channel.
    readers: list[str | None] = [] if project.user_id is not None else [None]
    readers.extend(user_id for user_id, level in members.items() if level >= LEVEL_READ)
    for reader in readers:
        try:
            announce(reader, project_id, ticket_id)
        except Exception:
            _logger.warning("A task-filed notice failed for one reader", exc_info=True)
