"""Whether a task an Omni chat recorded has started: handed to another agent, or its own.

The chat labels a hand-off with the receiving thread and itself, and sends the request
into that thread as an item with a known id. Any output after it means the receiving
agent took a turn on it. A task kept for the agent's own workers is labeled with the
chat only; its back-office worker's own output, or the task leaving its first stage,
means it started. Nothing else is stored.
"""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Any

from omnigent.entities.conversation import NON_CONTENT_ITEM_TYPES
from omnigent.errors import StaleCursorError
from omnigent.factory.stall import HANDED_OFF_LABEL

if TYPE_CHECKING:
    from omnigent.planes.project_records import Ticket
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: The receiving agent's thread a handed-off task was sent into.
HAND_OFF_THREAD_LABEL = "omni-via-thread"
#: The chat that handed it off, which hears when it doesn't start.
HAND_OFF_CHAT_LABEL = "omni-via-chat"
#: A hand-off whose agent hasn't taken a turn on it this long after it was sent is stalled.
HAND_OFF_STALL_SECONDS = 5 * 60
#: A task for the agent's own workers with no worker this long after it's recorded gets
#: its worker started again.
OWN_WORK_RETRY_SECONDS = 60


def hand_off_item_id(ticket_id: str, thread_id: str) -> str:
    """The id of the request item a hand-off of *ticket_id* puts in *thread_id*."""
    seed = f"omni-hand-off:{ticket_id}:{thread_id}"
    return hashlib.sha256(seed.encode()).hexdigest()[:32]


def hand_off_stall_reason(agent: str, waited_seconds: float) -> str:
    """Why a hand-off that hasn't started is flagged Stuck, in the person's words."""
    return f"{agent} hasn't started it after {max(int(waited_seconds // 60), 1)} min"


def own_work_stall_reason(waited_seconds: float) -> str:
    """Why a task nobody has started on is flagged Stuck, in the person's words."""
    return f"Work on it hasn't started after {max(int(waited_seconds // 60), 1)} min"


def _label(ticket: Ticket, key: str) -> str | None:
    return next(
        (label.get("value") or None for label in ticket.labels if label.get("key") == key), None
    )


#: Items read after the request when looking for the receiving agent's own output.
_ITEMS_READ = 20


def _agent_wrote(item: Any) -> bool:
    """An item the session's own agent produced: not an input, a notice or an error."""
    if item.type in NON_CONTENT_ITEM_TYPES:
        return False
    return item.type != "message" or getattr(item.data, "role", None) == "assistant"


def hand_off_started(store: ConversationStore, ticket_id: str, thread_id: str) -> bool | None:
    """Whether the receiving agent has taken a turn on the hand-off's request.

    :returns: ``None`` when it can't be told: the request isn't in the thread, as for a
        delivery that failed, or the thread can't be read.
    """
    try:
        after = store.list_items(
            thread_id, limit=_ITEMS_READ, after=hand_off_item_id(ticket_id, thread_id)
        )
    except StaleCursorError:
        return None
    except Exception:
        _logger.warning("Couldn't read hand-off thread %s", thread_id, exc_info=True)
        return None
    # Another chat's hand-off or a re-send lands in the same thread; only a reply counts.
    return any(_agent_wrote(item) for item in after.data)


def worker_started(store: ConversationStore, session_id: str) -> bool | None:
    """Whether a task's worker session has produced anything; ``None`` when unreadable."""
    try:
        items = store.list_items(session_id, limit=_ITEMS_READ)
    except Exception:
        _logger.warning("Couldn't read worker session %s", session_id, exc_info=True)
        return None
    return any(_agent_wrote(item) for item in items.data)


def hand_off_view(
    ticket: Ticket, store: ConversationStore | None, now: int
) -> dict[str, Any] | None:
    """Who a handed-off task went to and whether they've started; ``None`` for other tasks."""
    agent = _label(ticket, HANDED_OFF_LABEL)
    if agent is None:
        return None
    thread_id = _label(ticket, HAND_OFF_THREAD_LABEL)
    started = (
        hand_off_started(store, ticket.id, thread_id)
        if store is not None and thread_id is not None
        else None
    )
    return {
        "agent": agent,
        "session_id": thread_id,
        # None when the server can't tell, which never reads as stalled.
        "started": started,
        "since": ticket.created_at,
        "stalled": started is False and now - ticket.created_at >= HAND_OFF_STALL_SECONDS,
    }
