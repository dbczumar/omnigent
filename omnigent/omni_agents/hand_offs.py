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
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from omnigent.entities.conversation import NON_CONTENT_ITEM_TYPES
from omnigent.errors import StaleCursorError
from omnigent.factory.stall import HANDED_OFF_LABEL

if TYPE_CHECKING:
    from collections.abc import Iterator

    from omnigent.planes.project_records import Ticket
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: The receiving agent's thread a handed-off task was sent into.
HAND_OFF_THREAD_LABEL = "omni-via-thread"
#: The chat that handed it off, which hears when it doesn't start.
HAND_OFF_CHAT_LABEL = "omni-via-chat"
#: On a task flagged Stuck because work it waits on is: that ticket, as ``project:ticket``.
STUCK_VIA_LABEL = "stuck-via"
#: On an Urgent task asked about on its worker's first failure: that restart cycle's key.
#: Unlike a Stuck flag, it keeps the task watched, so the ask clears when the worker is back.
URGENT_ASK_LABEL = "stuck-urgent"
#: On a task one agent's thread recorded for another agent's chat: that asking chat.
ASKED_BY_LABEL = "omni-asked-by"
#: On that task: the asking chat's ticket the hand-off request named, as ``project:ticket``.
HAND_OFF_REF_LABEL = "omni-hand-off-ref"
#: On a hand-off not sent yet because the agent that recorded it is at its monthly spend
#: limit; the receiving agent's work would spend past it. Sent once the limit allows.
HAND_OFF_HELD_LABEL = "omni-via-held"
#: On a held hand-off once sent: when, in epoch seconds, so its stall wait starts then.
HAND_OFF_SENT_AT_LABEL = "omni-via-sent-at"
#: On a stalled hand-off the chat took over for its own workers: when, in epoch seconds, so
#: its own-work wait starts then rather than when it was handed off.
TAKEN_OVER_AT_LABEL = "omni-taken-over-at"
#: A hand-off whose agent hasn't taken a turn on it this long after it was sent is stalled.
HAND_OFF_STALL_SECONDS = 5 * 60
#: A task for the agent's own workers with no worker this long after it's recorded gets
#: its worker started again.
OWN_WORK_RETRY_SECONDS = 60


def hand_off_item_id(ticket_id: str, thread_id: str) -> str:
    """The id of the request item a hand-off of *ticket_id* puts in *thread_id*."""
    seed = f"omni-hand-off:{ticket_id}:{thread_id}"
    return hashlib.sha256(seed.encode()).hexdigest()[:32]


#: The ``event_type`` of the chat item that records which agent task the person named.
HAND_OFF_NAMED_EVENT = "omni.hand_off.named"


def hand_off_named_item_id(ticket_id: str, receiver_id: str) -> str:
    """The id of the chat item that records the person naming *receiver_id* for *ticket_id*."""
    seed = f"omni-hand-off-named:{ticket_id}:{receiver_id}"
    return hashlib.sha256(seed.encode()).hexdigest()[:32]


def hand_off_still_stalled_reason(agent: str, waited_seconds: float) -> str:
    """Why a hand-off sent again that still hasn't started is flagged Stuck."""
    return f"{agent} still hasn't started it after {max(int(waited_seconds // 60), 1)} min"


def hand_off_stall_reason(agent: str, waited_seconds: float) -> str:
    """Why a hand-off that hasn't started is flagged Stuck, in the person's words."""
    return f"{agent} hasn't started it after {max(int(waited_seconds // 60), 1)} min"


def hand_off_failure_reason(agent: str, cause: str) -> str:
    """Why a hand-off whose agent's chat failed in a way a retry won't fix is flagged Stuck."""
    return f"{agent} couldn't start it: {cause}"


def own_work_stall_reason(waited_seconds: float) -> str:
    """Why a task nobody has started on is flagged Stuck, in the person's words."""
    return f"Work on it hasn't started after {max(int(waited_seconds // 60), 1)} min"


#: Between a role's name and the minutes, in why a ticket no worker started is Stuck. Unlike
#: the hand-off stall's wording, so the two flags are told apart.
_ROLE_UNSTARTED = " hasn't picked it up after "


def role_unstarted_reason(role_name: str, waited_seconds: float) -> str:
    """Why a ticket assigned to *role_name* that no worker started on is flagged Stuck."""
    return f"{role_name}{_ROLE_UNSTARTED}{max(int(waited_seconds // 60), 1)} min"


def is_role_unstarted_reason(reason: str) -> bool:
    """Whether a Stuck reason is :func:`role_unstarted_reason`'s, whatever the role is called."""
    return _ROLE_UNSTARTED in reason and reason.endswith(" min")


#: How long a started worker may go without writing anything while its task hasn't moved.
OWN_WORK_QUIET_SECONDS = 2 * HAND_OFF_STALL_SECONDS


#: Why a task whose worker never got a host is flagged Stuck, in the person's words.
OWN_WORK_NO_HOST_REASON = "No host is available to run it"


def own_work_quiet_reason(quiet_seconds: float) -> str:
    """Why a task whose work stopped is flagged Stuck, in the person's words."""
    return f"Work on it stopped {max(int(quiet_seconds // 60), 1)} min ago"


def _label(ticket: Ticket, key: str) -> str | None:
    return next(
        (label.get("value") or None for label in ticket.labels if label.get("key") == key), None
    )


def hand_off_held(ticket: Ticket) -> bool:
    """Whether *ticket* is a hand-off its recording agent's spend limit hasn't let go yet."""
    return _label(ticket, HAND_OFF_HELD_LABEL) is not None


#: The ``event_type`` of the chat item the server writes when it holds a hand-off back.
HAND_OFF_HELD_EVENT = "omni.hand_off.held"


def hand_off_held_item_id(ticket_id: str) -> str:
    """The id of the chat item that records the server holding *ticket_id*'s hand-off."""
    seed = f"omni-hand-off-held:{ticket_id}"
    return hashlib.sha256(seed.encode()).hexdigest()[:32]


def record_hold(store: ConversationStore, chat_id: str, held: dict[str, Any]) -> None:
    """Record in *chat_id* what the held hand-off *held* is to send, and where.

    It goes in the chat, where nothing on the board can write it, so a board edit can't
    make a hold or aim one at another session.
    """
    from omnigent.entities import NewConversationItem
    from omnigent.entities.conversation import ResourceEventData

    stable_id = hand_off_held_item_id(held["ticket_id"])
    store.append(
        chat_id,
        [
            NewConversationItem(
                type="resource_event",
                stable_id=stable_id,
                response_id="hand_off_held_" + stable_id,
                data=ResourceEventData(
                    event_type=HAND_OFF_HELD_EVENT,
                    resource_id=held["ticket_id"],
                    resource_type="hand_off",
                    resource=held,
                ),
            )
        ],
    )


def held_record(store: ConversationStore, chat_id: str, ticket_id: str) -> dict[str, Any] | None:
    """What :func:`record_hold` wrote in *chat_id* for *ticket_id*, else ``None``."""
    item = store.get_item(chat_id, hand_off_held_item_id(ticket_id))
    data = getattr(item, "data", None)
    resource = getattr(data, "resource", None)
    if (
        item is None
        or item.type != "resource_event"
        or getattr(data, "event_type", None) != HAND_OFF_HELD_EVENT
        or not isinstance(resource, dict)
        or resource.get("ticket_id") != ticket_id
    ):
        return None
    return resource


def hand_off_sent_at(ticket: Ticket) -> float:
    """When *ticket*'s hand-off request was sent: when it was filed, unless it was held."""
    sent = _label(ticket, HAND_OFF_SENT_AT_LABEL)
    try:
        return max(float(ticket.created_at), float(sent)) if sent else float(ticket.created_at)
    except ValueError:
        return float(ticket.created_at)


#: A chat recording a task with the same title as its own task this soon after is repeating
#: the request, not asking for a second one.
DUPLICATE_TASK_SECONDS = 5 * 60
#: Pages of tickets read around that moment; each holds up to 100.
_DUPLICATE_PAGES = 3
#: What a repeat must share with the task it repeats: who does it and who asked for it, so
#: a hand-off to another agent, or another asker's request, is never folded into it.
DUPLICATE_MATCH_LABELS = (HAND_OFF_THREAD_LABEL, ASKED_BY_LABEL, HAND_OFF_REF_LABEL)


def same_chat_duplicate(
    factory: Any,
    project: Any,
    *,
    title: str,
    chat_id: str,
    at: int,
    labels: dict[str, str | None],
    exclude_id: str | None = None,
    open_only: bool = False,
) -> Ticket | None:
    """The chat's own not-cancelled task on *project* that *title* repeats, if any.

    It was recorded within :data:`DUPLICATE_TASK_SECONDS` of *at* (epoch seconds, as a
    ticket's ``created_at``) and carries the values *labels* gives for
    :data:`DUPLICATE_MATCH_LABELS`, ``None`` meaning absent. With *open_only*, one that
    ended or is flagged Stuck doesn't count either: asking again is then a new request.
    """
    from omnigent.factory.stages import CANCELLED, project_stages
    from omnigent.factory.sub_tasks import STUCK_LABEL
    from omnigent.planes.project_records import factory_settings

    wanted = title.strip().casefold()
    stages = project_stages(factory_settings(project.config))
    # Newest first from just after the window, so a busy board's later tickets aren't read.
    after: str | None = f"{at + DUPLICATE_TASK_SECONDS + 1}:{'0' * 32}"
    for _ in range(_DUPLICATE_PAGES):
        page = factory.tickets.list_tickets(project.id, after=after)
        for ticket in page.items:
            if ticket.created_at < at - DUPLICATE_TASK_SECONDS:
                return None
            if (
                ticket.id == exclude_id
                or ticket.number is None
                or abs(ticket.created_at - at) > DUPLICATE_TASK_SECONDS
                or _label(ticket, HAND_OFF_CHAT_LABEL) != chat_id
                or ticket.title.strip().casefold() != wanted
                or any(_label(ticket, key) != labels.get(key) for key in DUPLICATE_MATCH_LABELS)
            ):
                continue
            stage = stages.get(ticket.stage_id)
            if stage is not None and stage.is_complete:
                if open_only or stage.outcome == CANCELLED:
                    continue
            if open_only and _label(ticket, STUCK_LABEL) is not None:
                continue
            return ticket
        after = page.next_cursor
        if after is None:
            return None
    return None


#: Items read after the request when looking for the receiving agent's own output.
_ITEMS_READ = 20


def agent_wrote(item: Any) -> bool:
    """An item the session's own agent produced: not an input, a notice or an error."""
    if item.type in NON_CONTENT_ITEM_TYPES:
        return False
    return item.type != "message" or getattr(item.data, "role", None) == "assistant"


def hand_off_echo(store: ConversationStore, ticket_id: str, thread_id: str) -> Any | None:
    """The transcript item that took a hand-off's request in place of its saved one.

    A native thread's transcript replaces the saved request under another id; the
    store records which. A request cancelled or dropped before that has no such item.
    """
    echo_id = store.factory_delivery_echo(thread_id, hand_off_item_id(ticket_id, thread_id))
    return store.get_item(thread_id, echo_id) if echo_id is not None else None


def _reply_page(after: str) -> dict[str, Any]:
    """The arguments of a thread read for the reply after the item *after*."""
    return {"limit": _ITEMS_READ, "after": after}


def _messages_page(after: str | None, order: str) -> dict[str, Any]:
    """The arguments of a read of a page of a session's messages past the item *after*."""
    return {"limit": _CHAT_MESSAGES_PAGE, "after": after, "order": order, "type": "message"}


def hand_off_started(store: ConversationStore, ticket_id: str, thread_id: str) -> bool | None:
    """Whether the receiving agent has taken a turn on the hand-off's request.

    :returns: ``False`` while the request isn't in the thread, as for a delivery that
        failed; ``None`` when the thread can't be read.
    """
    readable, reply = hand_off_reply(store, ticket_id, thread_id)
    return reply is not None if readable else None


def hand_off_reply(store: ConversationStore, ticket_id: str, thread_id: str) -> tuple[bool, Any]:
    """The receiving agent's first item after the hand-off's request, if it has written one.

    :returns: ``(readable, reply)``: *reply* is ``None`` while the request isn't in the
        thread or has no reply yet; *readable* is ``False`` when the thread can't be read.
    """
    request_id = hand_off_item_id(ticket_id, thread_id)
    try:
        try:
            after = store.list_items(thread_id, **_reply_page(request_id))
        except StaleCursorError:
            echo = hand_off_echo(store, ticket_id, thread_id)
            if echo is None:
                return True, None
            after = store.list_items(thread_id, **_reply_page(echo.id))
    except Exception:
        _logger.warning("Couldn't read hand-off thread %s", thread_id, exc_info=True)
        return False, None
    # Another chat's hand-off or a re-send lands in the same thread; only a reply counts.
    return True, next((item for item in after.data if agent_wrote(item)), None)


#: How long a receiving agent's turn must have been over, with nothing recorded and no
#: reply to the handing chat, before its hand-off counts as declined.
HAND_OFF_DECLINED_SECONDS = 60
#: The receiving agent's reply is quoted in a declined hand-off's flag cut to this.
_DECLINED_REPLY_MAX = 120


def _first_line(item: Any) -> str | None:
    return next((line.strip() for line in message_text(item).splitlines() if line.strip()), None)


def hand_off_declined(
    store: ConversationStore,
    ticket_id: str,
    thread_id: str,
    chat_id: str | None,
    *,
    idle: bool,
    now: float,
) -> tuple[float | None, str | None]:
    """Whether the turn that answered a hand-off ended without taking it, and why.

    That turn is the receiving agent's output after the request, up to the thread's next
    input; it is over once that input comes, or the thread is *idle*. Judged on that turn
    alone, so later turns in a shared thread don't change the answer. Its agent wrote, which
    counts as a start, yet the caller found nothing recorded or acknowledged, and it sent the
    handing chat no message: as when a turn without its task tools says it can't file it.

    :returns: ``(due, cause)``. *cause* quotes the first line of the agent's reply, e.g.
        ``'its turn ended without taking it. It said: "I couldn't file it."'``, once the turn
        has been over :data:`HAND_OFF_DECLINED_SECONDS` (the stall window for a reply that
        asks something); before then it's ``None`` and *due* says when. Both are ``None`` when
        it doesn't apply: the turn is still going, the agent messaged the chat, or the
        thread or chat can't be read.
    """
    request_id = hand_off_item_id(ticket_id, thread_id)
    try:
        try:
            after = store.list_items(thread_id, **_reply_page(request_id))
        except StaleCursorError:
            echo = hand_off_echo(store, ticket_id, thread_id)
            if echo is None:
                return None, None
            after = store.list_items(thread_id, **_reply_page(echo.id))
    except Exception:
        _logger.warning("Couldn't read hand-off thread %s", thread_id, exc_info=True)
        return None, None
    turn: list[Any] = []
    next_input = False
    for item in after.data:
        if item.type == "message" and getattr(item.data, "role", None) == "user":
            next_input = True
            break
        if agent_wrote(item):
            turn.append(item)
    if not turn or not (next_input or idle):
        return None, None
    if chat_id is None or _messaged_chat(store, chat_id, thread_id, turn[0].created_at):
        return None, None
    replies = [item for item in turn if item.type == "message"]
    asks = bool(replies) and message_text(replies[-1]).rstrip().endswith("?")
    due = float(turn[-1].created_at) + (
        HAND_OFF_STALL_SECONDS if asks else HAND_OFF_DECLINED_SECONDS
    )
    if now < due:
        return due, None
    said = next((line for item in replies if (line := _first_line(item))), None)
    cause = "its turn ended without taking it"
    if said is None:
        return due, cause
    if len(said) > _DECLINED_REPLY_MAX:
        said = said[: _DECLINED_REPLY_MAX - 1] + "…"
    return due, f'{cause}. It said: "{said}"'


#: How a message another session sent into a chat starts; the server writes it.
_PEER_MESSAGE_PREFIX = "[Message from session "
#: Messages read per page, and pages at most, back to the hand-off in the handing chat.
_CHAT_MESSAGES_PAGE = 100
_CHAT_MESSAGE_PAGES = 5
_TASK_NUMBER = re.compile(r"\bT-(\d+)\b")


def message_text(item: Any) -> str:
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


#: How far back a reply's batch of requests can start when the agent hasn't replied before.
_REQUESTS_WINDOW_SECONDS = 60 * 60

_REQUEST_NUMBER = re.compile(r"recorded this as T-(\d+) and handed it to you")


def _batch_numbers(
    store: ConversationStore,
    thread_id: str,
    chat_id: str,
    request_item_id: str,
    after: int,
    until: int,
) -> set[int] | None:
    """The chat's task numbers in the hand-off requests a reply at *until* can be answering.

    Those the chat sent into *thread_id* after *after*, the agent's previous reply, and by
    *until*: an earlier one was answered already, and a later one's number may equal one of
    the agent's own. Read outward from this hand-off's own request item, so a thread busy
    since doesn't push the batch out of reach.

    :returns: The numbers, or ``None`` when the thread can't be read that far.
    """
    header = f"{_PEER_MESSAGE_PREFIX}{chat_id}]"
    found: set[int] = set()
    for order in ("desc", "asc"):
        cursor = request_item_id
        for _ in range(_CHAT_MESSAGE_PAGES):
            try:
                page = store.list_items(thread_id, **_messages_page(cursor, order))
            except Exception:
                _logger.warning("Couldn't read hand-off thread %s", thread_id, exc_info=True)
                return None
            past = False
            for item in page.data:
                if not after < item.created_at <= until:
                    past = True
                    break
                text = message_text(item)
                if getattr(item.data, "role", None) == "user" and text.startswith(header):
                    found.update(int(n) for n in _REQUEST_NUMBER.findall(text))
            if past or not page.data or not page.has_more:
                break
            cursor = page.data[-1].id
        else:
            return None
    return found


def _chat_messages(store: ConversationStore, chat_id: str) -> Iterator[Any]:
    """The chat's messages, newest first; raises when the chat can't be read."""
    older_than: str | None = None
    for _ in range(_CHAT_MESSAGE_PAGES):
        page = store.list_items(chat_id, **_messages_page(older_than, "desc"))
        yield from page.data
        if not page.data or not page.has_more:
            return
        older_than = page.data[-1].id


#: How soon after a chat records a task its request reaches the agent's thread, at most.
_REQUEST_SENT_WITHIN_SECONDS = 10 * 60
#: Settled answers, by (thread, chat, number, since): once the window has passed, the
#: thread's messages from then don't change, so each pass needn't read them again.
_requested_settled: dict[tuple[str, str, int, int], bool] = {}
_REQUESTED_SETTLED_MAX = 4096


def hand_off_requested(
    store: ConversationStore, thread_id: str, chat_id: str, number: int | None, since: int
) -> bool:
    """Whether *chat_id* sent the thread the request for its task *number*, recorded at *since*.

    The proof for a hand-off sent before the server kept a record of each delivery: the
    server-written message from that chat that hands this task over, soon after it was
    recorded. ``False`` when none is found or the thread can't be read.
    """
    if number is None:
        return False
    key = (thread_id, chat_id, number, since)
    if key in _requested_settled:
        return _requested_settled[key]
    header = f"{_PEER_MESSAGE_PREFIX}{chat_id}]"
    found = False
    try:
        for item in _chat_messages(store, thread_id):
            if item.created_at < since:
                break
            if item.created_at > since + _REQUEST_SENT_WITHIN_SECONDS:
                continue
            text = message_text(item)
            if getattr(item.data, "role", None) != "user" or not text.startswith(header):
                continue
            match = _REQUEST_NUMBER.search(text[len(header) :])
            if match is not None and int(match.group(1)) == number:
                found = True
                break
    except Exception:
        _logger.warning("Couldn't read hand-off thread %s", thread_id, exc_info=True)
        return False
    if time.time() > since + _REQUEST_SENT_WITHIN_SECONDS:
        if len(_requested_settled) >= _REQUESTED_SETTLED_MAX:
            _requested_settled.clear()
        _requested_settled[key] = found
    return found


def _messaged_chat(store: ConversationStore, chat_id: str, thread_id: str, since: int) -> bool:
    """Whether *thread_id* has sent the chat a message since *since*; ``True`` if unreadable."""
    header = f"{_PEER_MESSAGE_PREFIX}{thread_id}]"
    try:
        for item in _chat_messages(store, chat_id):
            if item.created_at < since:
                return False
            if getattr(item.data, "role", None) == "user" and message_text(item).startswith(
                header
            ):
                return True
    except Exception:
        _logger.warning("Couldn't read hand-off chat %s", chat_id, exc_info=True)
        return True
    return False


def _acknowledging_reply(
    store: ConversationStore, chat_id: str, thread_id: str, since: int, number: int
) -> tuple[Any, int] | None:
    """The thread's message into the chat acknowledging task *number*, and when the thread's
    message before it came; ``None`` when none has come or the chat can't be read."""
    header = f"{_PEER_MESSAGE_PREFIX}{thread_id}]"
    # The thread's messages into the chat, newest first, back to the earliest a batch with
    # this hand-off can start. Its acknowledgement is the first after the hand-off naming its
    # number: a later one may name it only because it equals one of the agent's own.
    replies: list[Any] = []
    try:
        for item in _chat_messages(store, chat_id):
            if item.created_at < since - _REQUESTS_WINDOW_SECONDS:
                break
            if getattr(item.data, "role", None) == "user" and message_text(item).startswith(
                header
            ):
                replies.append(item)
    except Exception:
        _logger.warning("Couldn't read hand-off chat %s", chat_id, exc_info=True)
        return None
    answers = [
        i
        for i, item in enumerate(replies)
        if item.created_at >= since and number in _numbers(message_text(item)[len(header) :])
    ]
    if not answers:
        return None
    reply = replies[answers[-1]]
    earlier = replies[answers[-1] + 1 :]
    previous = earlier[0].created_at if earlier else since - _REQUESTS_WINDOW_SECONDS
    return reply, previous


def hand_off_acknowledgement(
    store: ConversationStore,
    chat_id: str,
    thread_id: str,
    ticket_id: str,
    since: int,
    number: int | None,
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
    found = _acknowledging_reply(store, chat_id, thread_id, since, number)
    if found is None:
        return None
    reply, previous = found
    requested = _batch_numbers(
        store,
        thread_id,
        chat_id,
        hand_off_item_id(ticket_id, thread_id),
        previous,
        reply.created_at,
    )
    if requested is None:
        return ""
    header = f"{_PEER_MESSAGE_PREFIX}{thread_id}]"
    theirs = _their_number(message_text(reply)[len(header) :], number, requested)
    return f"T-{theirs}" if theirs is not None else ""


def worker_started(store: ConversationStore, session_id: str) -> bool | None:
    """Whether a task's worker session has produced anything; ``None`` when unreadable."""
    try:
        items = store.list_items(session_id, limit=_ITEMS_READ)
    except Exception:
        _logger.warning("Couldn't read worker session %s", session_id, exc_info=True)
        return None
    return any(agent_wrote(item) for item in items.data)


def worker_last_active(store: ConversationStore, session_id: str) -> int | None:
    """When a worker session last wrote or was written to; ``None`` when unreadable or empty."""
    try:
        items = store.list_items(session_id, limit=1, order="desc")
    except Exception:
        _logger.warning("Couldn't read worker session %s", session_id, exc_info=True)
        return None
    return items.data[0].created_at if items.data else None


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
        hand_off_acknowledgement(
            store, chat_id, thread_id, ticket.id, ticket.created_at, ticket.number
        )
        if chat_id is not None
        else None
    )
    return (True if acknowledged is not None else started), acknowledged


def hand_off_page_reads(ticket: Ticket) -> list[tuple[str, dict[str, Any]]]:
    """The first ``list_items`` reads :func:`hand_off_progress` makes for *ticket*, each as
    its session and arguments, for a caller that reads many tickets' together."""
    thread_id = _label(ticket, HAND_OFF_THREAD_LABEL)
    if thread_id is None:
        return []
    reads = [(thread_id, _reply_page(hand_off_item_id(ticket.id, thread_id)))]
    chat_id = _label(ticket, HAND_OFF_CHAT_LABEL)
    if chat_id is not None and ticket.number is not None:
        reads.append((chat_id, _messages_page(None, "desc")))
    return reads


def hand_off_batch_reads(
    store: ConversationStore, ticket: Ticket
) -> list[tuple[str, dict[str, Any]]]:
    """The thread reads :func:`hand_off_progress` makes next for an acknowledged *ticket*,
    as :func:`hand_off_page_reads` gives them, found from its chat read through *store*."""
    thread_id = _label(ticket, HAND_OFF_THREAD_LABEL)
    chat_id = _label(ticket, HAND_OFF_CHAT_LABEL)
    if thread_id is None or chat_id is None or ticket.number is None:
        return []
    if _acknowledging_reply(store, chat_id, thread_id, ticket.created_at, ticket.number) is None:
        return []
    request_item_id = hand_off_item_id(ticket.id, thread_id)
    return [(thread_id, _messages_page(request_item_id, order)) for order in ("desc", "asc")]


def hand_off_view(
    ticket: Ticket,
    store: ConversationStore | None,
    now: int,
    receiver: Ticket | None = None,
    asking: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Who a handed-off task went to and whether they've started; ``None`` for other tasks.

    *receiver* is the agent's own ticket the task is linked to, when there is one: its
    number is the agent's task, and a linked task has been acknowledged, so it has started.
    *asking* refers to that ticket while it waits on a person, so the row folds its ask in
    rather than repeat the question.
    """
    agent = _label(ticket, HANDED_OFF_LABEL)
    if agent is None:
        return None
    if receiver is not None and receiver.number:
        # The linked ticket answers both, so the thread and chat needn't be read.
        started, acknowledged = True, f"T-{receiver.number}"
    elif store is not None:
        started, acknowledged = hand_off_progress(store, ticket)
        started = True if receiver is not None else started
    else:
        started, acknowledged = (True if receiver is not None else None), None
    return {
        "agent": agent,
        "session_id": _label(ticket, HAND_OFF_THREAD_LABEL),
        # None when the thread can't be read, which never reads as stalled.
        "started": started,
        "acknowledged": acknowledged is not None,
        # The receiving agent's own task number, from its acknowledgement or its link.
        "their_task": acknowledged or None,
        "asking": asking if receiver is not None else None,
        "since": ticket.created_at,
        # One the spend limit holds was never sent, so it can't have stalled.
        "stalled": started is False
        and not hand_off_held(ticket)
        and now - hand_off_sent_at(ticket) >= HAND_OFF_STALL_SECONDS,
    }


def hand_off_delivered(factory: Any, ticket_id: str, thread_id: str) -> bool:
    store = factory.conversation_store
    item_id = hand_off_item_id(ticket_id, thread_id)
    return store is not None and (
        store.get_item(thread_id, item_id) is not None
        or hand_off_echo(store, ticket_id, thread_id) is not None
    )


def hand_off_sent(factory: Any, ticket: Ticket, chat_id: str, thread_id: str) -> bool:
    """Whether the server sent *chat_id*'s request for *ticket* into the agent's *thread_id*.

    Its delivery record is the proof; a request sent before those records were kept is
    proved by its message instead.
    """
    store = factory.conversation_store
    return hand_off_delivered(factory, ticket.id, thread_id) or (
        store is not None
        and hand_off_requested(store, thread_id, chat_id, ticket.number, ticket.created_at)
    )


#: Pages of the requesting board's open tickets read to find a hand-off; each holds 100.
_HAND_OFF_PAGES = 5


def open_hand_off(factory: Any, chat: Any, agent_project_id: str) -> Ticket | None:
    """The open task *chat* handed to the agent whose board is *agent_project_id*, if any.

    The hand-off record is the requesting board's ticket, labeled with the chat that
    handed it off and the agent's thread it went to. It is what lets the agent's sessions
    report back to that one chat, and only while the task is open there.
    """
    return next(open_hand_offs(factory, chat, agent_project_id), None)


def open_hand_offs(factory: Any, chat: Any, agent_project_id: str) -> Iterator[Ticket]:
    """Each open task *chat* handed to the agent whose board is *agent_project_id*."""
    return _hand_offs(factory, chat, agent_project_id, open_only=True)


def sent_hand_offs(factory: Any, chat: Any, agent_project_id: str) -> Iterator[Ticket]:
    """Each task *chat* handed to the agent whose board is *agent_project_id*, open or closed."""
    return _hand_offs(factory, chat, agent_project_id, open_only=False)


def _hand_offs(
    factory: Any, chat: Any, agent_project_id: str, *, open_only: bool
) -> Iterator[Ticket]:
    from omnigent.factory.stages import project_stages
    from omnigent.planes.project_records import factory_settings

    if not chat.project_id or chat.project_id == agent_project_id:
        return
    project = factory.project(chat.project_id, refresh_gate=False)
    if project is None:
        return
    stages = project_stages(factory_settings(project.config)).stages
    open_stages = [stage.id for stage in stages if not stage.is_complete]
    scanned = open_stages if open_only else [stage.id for stage in stages]
    if not scanned:
        return
    threads: dict[str, bool] = {}
    after: str | None = None
    for _ in range(_HAND_OFF_PAGES):
        page = factory.tickets.scan_ticket_page(project.id, scanned, after=after)
        for ticket in page.items:
            thread_id = _label(ticket, HAND_OFF_THREAD_LABEL)
            if thread_id is None or _label(ticket, HAND_OFF_CHAT_LABEL) != chat.id:
                continue
            if thread_id not in threads:
                thread = factory.session_conversation(thread_id, label_keys=())
                threads[thread_id] = thread is not None and thread.project_id == agent_project_id
            # Labels are writable from the board; the request the server put in the agent's
            # thread is what proves this chat handed the task to that agent.
            if threads[thread_id] and hand_off_sent(factory, ticket, chat.id, thread_id):
                yield ticket
        after = page.next_cursor
        if after is None:
            return
