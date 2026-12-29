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
import re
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

    :returns: ``False`` while the request isn't in the thread, as for a delivery that
        failed; ``None`` when the thread can't be read.
    """
    try:
        after = store.list_items(
            thread_id, limit=_ITEMS_READ, after=hand_off_item_id(ticket_id, thread_id)
        )
    except StaleCursorError:
        return False
    except Exception:
        _logger.warning("Couldn't read hand-off thread %s", thread_id, exc_info=True)
        return None
    # Another chat's hand-off or a re-send lands in the same thread; only a reply counts.
    return any(_agent_wrote(item) for item in after.data)


#: How a message another session sent into a chat starts; the server writes it.
_PEER_MESSAGE_PREFIX = "[Message from session "
#: Messages read per page, and pages at most, back to the hand-off in the handing chat.
_CHAT_MESSAGES_PAGE = 100
_CHAT_MESSAGE_PAGES = 5
_TASK_NUMBER = re.compile(r"\bT-(\d+)\b")


def _message_text(item: Any) -> str:
    content = getattr(item.data, "content", None) or []
    return "".join(block.get("text") or "" for block in content if isinstance(block, dict))


#: Ever finer ways to split a reply, so one that answers several hand-offs at once pairs
#: each request's number with the agent's own: by line, by sentence, then by clause.
_REPLY_SPLITS = (
    re.compile(r"\n+"),
    re.compile(r"\n+|;|(?<=[.!?])\s+"),
    re.compile(r"\n+|[;,\u00b7|]|(?<=[.!?])\s+"),
)


def _numbers(text: str) -> list[int]:
    return [int(n) for n in _TASK_NUMBER.findall(text)]


def _their_number(body: str, number: int, requested: set[int] | frozenset[int]) -> int | None:
    """The agent's own task number for request *number*, when its reply pairs them clearly.

    The request's number is quoted back beside the agent's. A reply answering several
    hand-offs names several pairs, so only a part naming *number*, none of the chat's other
    *requested* numbers, and exactly one other number counts; ``None`` when no part does,
    rather than show another task's number.
    """
    siblings = set(requested) - {number}
    for parts in ([body], *(split.split(body) for split in _REPLY_SPLITS)):
        others = {
            n
            for part in parts
            if number in (named := set(_numbers(part))) and not named & siblings
            for n in named
            if n != number
        }
        if len(others) == 1:
            return others.pop()
    return None


#: How far before a hand-off the chat's other requests to the same thread are read: a batch
#: is sent together, and older numbers may be the agent's own by now.
_REQUESTS_WINDOW_SECONDS = 60 * 60

_REQUEST_NUMBER = re.compile(r"recorded this as T-(\d+) and handed it to you")


def _requested_numbers(
    store: ConversationStore, thread_id: str, chat_id: str, since: int, until: int
) -> set[int]:
    """The chat's own task numbers in the hand-off requests it sent into *thread_id*.

    Only requests sent by *until*, when the reply came: the agent can't be answering a
    later one, and a later request's number may equal one of the agent's own.
    """
    header = f"{_PEER_MESSAGE_PREFIX}{chat_id}]"
    found: set[int] = set()
    older_than: str | None = None
    for _ in range(_CHAT_MESSAGE_PAGES):
        try:
            page = store.list_items(
                thread_id,
                limit=_CHAT_MESSAGES_PAGE,
                after=older_than,
                order="desc",
                type="message",
            )
        except Exception:
            _logger.warning("Couldn't read hand-off thread %s", thread_id, exc_info=True)
            return found
        for item in page.data:
            if item.created_at < since - _REQUESTS_WINDOW_SECONDS:
                return found
            text = _message_text(item)
            if (
                item.created_at <= until
                and getattr(item.data, "role", None) == "user"
                and text.startswith(header)
            ):
                found.update(int(n) for n in _REQUEST_NUMBER.findall(text))
        if not page.data or not page.has_more:
            return found
        older_than = page.data[-1].id
    return found


def hand_off_acknowledgement(
    store: ConversationStore, chat_id: str, thread_id: str, since: int, number: int | None
) -> str | None:
    """What the receiving agent's acknowledgement in the handing chat says, if one came.

    The agent answers from the thread the task was sent into, which every hand-off from
    the chat to that agent shares. So its acknowledgement is a message into the chat from
    that thread, after the hand-off, that names this task's number.

    :returns: Its own task number such as ``"T-3"``, ``""`` for an acknowledgement that
        names none, or ``None`` when none has come or the chat can't be read.
    """
    if number is None:
        return None
    header = f"{_PEER_MESSAGE_PREFIX}{thread_id}]"
    older_than: str | None = None
    for _ in range(_CHAT_MESSAGE_PAGES):
        try:
            page = store.list_items(
                chat_id,
                limit=_CHAT_MESSAGES_PAGE,
                after=older_than,
                order="desc",
                type="message",
            )
        except Exception:
            _logger.warning("Couldn't read hand-off chat %s", chat_id, exc_info=True)
            return None
        for item in page.data:
            if item.created_at < since:
                return None
            if getattr(item.data, "role", None) != "user":
                continue
            text = _message_text(item)
            if not text.startswith(header):
                continue
            body = text[len(header) :]
            if number not in _numbers(body):
                continue
            theirs = _their_number(
                body, number, _requested_numbers(store, thread_id, chat_id, since, item.created_at)
            )
            return f"T-{theirs}" if theirs is not None else ""
        if not page.data or not page.has_more:
            return None
        older_than = page.data[-1].id
    return None


def worker_started(store: ConversationStore, session_id: str) -> bool | None:
    """Whether a task's worker session has produced anything; ``None`` when unreadable."""
    try:
        items = store.list_items(session_id, limit=_ITEMS_READ)
    except Exception:
        _logger.warning("Couldn't read worker session %s", session_id, exc_info=True)
        return None
    return any(_agent_wrote(item) for item in items.data)


def hand_off_progress(store: ConversationStore, ticket: Ticket) -> tuple[bool | None, str | None]:
    """Whether a handed-off task's agent has started it, and its acknowledgement's task number.

    :returns: ``(started, acknowledged)``: *started* is ``False`` for one never sent or not
        taken up, ``None`` when that can't be read; *acknowledged* is as
        :func:`hand_off_acknowledgement` gives it.
    """
    thread_id = _label(ticket, HAND_OFF_THREAD_LABEL)
    if thread_id is None:
        # Not one this chat recorded (an older ticket, or labeled by hand): nothing to read.
        return None, None
    started = hand_off_started(store, ticket.id, thread_id)
    chat_id = _label(ticket, HAND_OFF_CHAT_LABEL)
    acknowledged = (
        hand_off_acknowledgement(store, chat_id, thread_id, ticket.created_at, ticket.number)
        if chat_id is not None
        else None
    )
    return (True if acknowledged is not None else started), acknowledged


def hand_off_view(
    ticket: Ticket, store: ConversationStore | None, now: int
) -> dict[str, Any] | None:
    """Who a handed-off task went to and whether they've started; ``None`` for other tasks."""
    agent = _label(ticket, HANDED_OFF_LABEL)
    if agent is None:
        return None
    started, acknowledged = hand_off_progress(store, ticket) if store is not None else (None, None)
    return {
        "agent": agent,
        "session_id": _label(ticket, HAND_OFF_THREAD_LABEL),
        # None when the thread can't be read, which never reads as stalled.
        "started": started,
        "acknowledged": acknowledged is not None,
        # The receiving agent's own task number, from its acknowledgement.
        "their_task": acknowledged or None,
        "since": ticket.created_at,
        "stalled": started is False and now - ticket.created_at >= HAND_OFF_STALL_SECONDS,
    }


def _hand_off_delivered(factory: Any, ticket_id: str, thread_id: str) -> bool:
    store = factory.conversation_store
    item_id = hand_off_item_id(ticket_id, thread_id)
    return store is not None and store.get_item(thread_id, item_id) is not None


#: Pages of the requesting board's open tickets read to find a hand-off; each holds 100.
_HAND_OFF_PAGES = 5


def open_hand_off(factory: Any, chat: Any, agent_project_id: str) -> Ticket | None:
    """The open task *chat* handed to the agent whose board is *agent_project_id*, if any.

    The hand-off record is the requesting board's ticket, labeled with the chat that
    handed it off and the agent's thread it went to. It is what lets the agent's sessions
    report back to that one chat, and only while the task is open there.
    """
    from omnigent.factory.stages import project_stages
    from omnigent.planes.project_records import factory_settings

    if not chat.project_id or chat.project_id == agent_project_id:
        return None
    project = factory.project(chat.project_id, refresh_gate=False)
    if project is None:
        return None
    open_stages = [
        stage.id
        for stage in project_stages(factory_settings(project.config)).stages
        if not stage.is_complete
    ]
    if not open_stages:
        return None
    threads: dict[str, bool] = {}
    after: str | None = None
    for _ in range(_HAND_OFF_PAGES):
        page = factory.tickets.scan_ticket_page(project.id, open_stages, after=after)
        for ticket in page.items:
            thread_id = _label(ticket, HAND_OFF_THREAD_LABEL)
            if thread_id is None or _label(ticket, HAND_OFF_CHAT_LABEL) != chat.id:
                continue
            if thread_id not in threads:
                thread = factory.session_conversation(thread_id, label_keys=())
                threads[thread_id] = thread is not None and thread.project_id == agent_project_id
            # Labels are writable from the board; the request the server put in the agent's
            # thread is what proves this chat handed the task to that agent.
            if threads[thread_id] and _hand_off_delivered(factory, ticket.id, thread_id):
                return ticket
        after = page.next_cursor
        if after is None:
            return None
    return None
