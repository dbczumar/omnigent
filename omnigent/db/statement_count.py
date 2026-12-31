"""Count the database statements one block of work runs, for its Server-Timing header.

A route's time on a remote database is mostly its round trips, so a step's statement count
says whether it is slow for having many statements or for having slow ones.

The count follows the block's context, so work it hands to a thread that copies the context,
such as :class:`~omnigent.util.dedicated_executor.DedicatedExecutor`, is counted, and other
requests' statements are not. Once installed, the listener runs for every statement in the
process, but outside a block it only reads one context variable.
"""

from __future__ import annotations

import contextvars
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Engine, event


class StatementCount:
    """Statements run so far in one :func:`counting_statements` block."""

    __slots__ = ("value",)

    def __init__(self) -> None:
        self.value = 0


_ACTIVE: contextvars.ContextVar[StatementCount | None] = contextvars.ContextVar(
    "statement_count", default=None
)
_install_lock = threading.Lock()


def _count(*_args: Any) -> None:
    count = _ACTIVE.get()
    if count is not None:
        # Unlocked: a block's statements run on one thread at a time.
        count.value += 1


def _install() -> None:
    # On the Engine class, so every engine counts, including ones created later.
    with _install_lock:
        if not event.contains(Engine, "before_cursor_execute", _count):
            event.listen(Engine, "before_cursor_execute", _count)


@contextmanager
def counting_statements() -> Iterator[StatementCount]:
    """Count the statements run in this block and in work it hands off with its context."""
    _install()
    count = StatementCount()
    token = _ACTIVE.set(count)
    try:
        yield count
    finally:
        _ACTIVE.reset(token)
