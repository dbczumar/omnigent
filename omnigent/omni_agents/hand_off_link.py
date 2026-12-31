"""Keep an Omni chat's hand-off ticket in step with the ticket its receiving agent filed.

The receiving agent files its own ticket on its board, labeled with the chat that asked
(ASKED_BY_LABEL) and with the reference the delivered request carried (HAND_OFF_REF_LABEL):
the chat's ticket. The server links the two when the receiver is filed, once the request is
shown to have been delivered to that board for that chat. A hand-off sent before requests
carried a reference is linked from the agent's acknowledgement, or from the one candidate filed
after it. Once the chat's ticket is linked to that receiver it records it as
``project:ticket`` under HAND_OFF_TASK_LABEL, which survives the cross-project related_ids
drop. From then on the chat's ticket closes when the receiver finishes or is cancelled,
with the receiver's result as its latest update, and a Stuck flag saying it hasn't started is
cleared. Its stage otherwise stays where the chat left it, and the Tasks row reads the link for
the agent's start and for any question the agent asks.

The failure watch's pass links what filing didn't, which also heals tickets recorded before
the link existed. The receiver's own event path only copies the state onto tickets already
linked.

Only a ticket on the agent's own board, filed from or for a hand-off the server delivered, is
ever linked or read, since the labels are writable from the board. The one exception is a
ticket the person named for the hand-off in their chat: the server records that in the chat,
and the record, not the label, is what keeps the link.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from omnigent.errors import OmnigentError
from omnigent.factory.access import FactoryCaller, project_access
from omnigent.factory.asks import answers, needs_human
from omnigent.factory.stages import CANCELLED, DONE, project_stages
from omnigent.factory.stall import (
    HANDED_OFF_LABEL,
    NEEDS_HUMAN_LABEL,
    closing_labels,
    system_event,
)
from omnigent.factory.sub_tasks import STUCK_LABEL, readable_level, task_ask
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_NAMED_EVENT,
    HAND_OFF_REF_LABEL,
    HAND_OFF_THREAD_LABEL,
    hand_off_failure_reason,
    hand_off_item_id,
    hand_off_named_item_id,
    hand_off_sent,
    hand_off_stall_reason,
    open_hand_offs,
    sent_hand_offs,
)
from omnigent.omni_agents.wakes import is_agent_board
from omnigent.planes.project_records import (
    EventActor,
    TicketChange,
    factory_enabled,
    factory_settings,
)

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.planes.project_records import Ticket, TicketEvent

_logger = logging.getLogger(__name__)

#: On a chat's ticket: the receiving agent's ticket for it, as ``project:ticket``.
HAND_OFF_TASK_LABEL = "omni-via-task"
#: Who the board shows for the receiver's result copied onto the chat's ticket.
HAND_OFF_REPORT_ACTOR_NAME = "hand-off-result"
#: The ``kind`` of the marker a sync writes, so its own close doesn't also post a chat line.
_SYNCED_KIND = "hand_off_synced"
#: Recent events read to tell a ticket has genuine activity on it.
_ACTIVITY_READ = 20
#: Children of a receiver read to tell whether any has started.
_CHILDREN_READ = 20
#: Pages of the agent board's tickets read to find the receiver a hand-off was filed as.
_BOARD_PAGES = 5


def _value(ticket: Ticket, key: str) -> str | None:
    return next(
        (label.get("value") or None for label in ticket.labels if label.get("key") == key), None
    )


def _has(ticket: Ticket, key: str) -> bool:
    return any(label.get("key") == key for label in ticket.labels)


def _without(ticket: Ticket, *keys: str) -> list[dict[str, str]]:
    return [dict(label) for label in ticket.labels if label.get("key") not in keys]


def _ref(ticket: Ticket, key: str) -> tuple[str, str] | None:
    value = _value(ticket, key)
    if value is None:
        return None
    project_id, _, ticket_id = value.partition(":")
    return (project_id, ticket_id) if project_id and ticket_id else None


def link_of(ticket: Ticket) -> tuple[str, str] | None:
    """The receiving agent's ticket a chat's ticket is linked to, as (project id, ticket id)."""
    return _ref(ticket, HAND_OFF_TASK_LABEL)


def reference_of(ticket: Ticket) -> tuple[str, str] | None:
    """The chat's ticket a receiver was filed for, by the request's reference, if it has one."""
    return _ref(ticket, HAND_OFF_REF_LABEL)


def _is_receiver(receiver: Ticket, chat_id: str, thread_id: str, board_id: str) -> bool:
    """Whether *receiver* is the agent board's ticket for a hand-off from *chat_id*.

    Filed from that chat, or recorded for the thread the chat handed it to.
    """
    return receiver.project_id == board_id and (
        _value(receiver, ASKED_BY_LABEL) == chat_id
        or _value(receiver, HAND_OFF_CHAT_LABEL) == thread_id
    )


def _hand_off_of(factory: FactoryRuntime, sender: Ticket) -> tuple[str, str, str] | None:
    """The (chat, thread, agent board) a chat's hand-off was sent with, if the server sent it.

    The labels are writable from the board, so the request the server put in the thread is
    the proof, as it is for the open hand-offs.
    """
    chat_id = _value(sender, HAND_OFF_CHAT_LABEL)
    thread_id = _value(sender, HAND_OFF_THREAD_LABEL)
    store = factory.conversation_store
    if chat_id is None or thread_id is None or store is None:
        return None
    thread = store.get_conversation(thread_id)
    if thread is None or not thread.project_id:
        return None
    if not hand_off_sent(factory, sender, chat_id, thread_id):
        return None
    return chat_id, thread_id, thread.project_id


def _references(receiver: Ticket, sender: Ticket, chat_id: str, board_id: str) -> bool:
    """Whether *receiver* was filed for *sender*'s delivered request, by its reference.

    The reference is only a claim, since the labels are writable from the board: it counts
    when the sender's request went to the receiver's board for the chat the receiver names
    as its asker, and the receiver came after it.
    """
    return (
        reference_of(receiver) == (sender.project_id, sender.id)
        and receiver.project_id == board_id
        and _value(receiver, ASKED_BY_LABEL) == chat_id
        and receiver.created_at >= sender.created_at
    )


def sender_of(factory: FactoryRuntime, receiver: Ticket) -> Ticket | None:
    """The chat's ticket *receiver* was filed for, when the link holds both ways.

    Works after that ticket has closed with the receiver's first finish, which the open
    checks can't see. Both labels are writable from the board, so the hand-off the server
    sent into the thread is the proof, as for the open hand-offs.
    """
    ref = reference_of(receiver)
    if ref is None:
        return None
    sender = factory.tickets.get_ticket(ref[0], ref[1])
    if sender is None:
        return None
    hand_off = _hand_off_of(factory, sender)
    if hand_off is None or not _is_receiver(receiver, *hand_off):
        return None
    if not _references(receiver, sender, hand_off[0], hand_off[2]):
        return None
    # A sender linked to another receiver belongs to that one, as link_by_reference holds.
    current = _linked(factory, sender)
    if current is not None and current.id != receiver.id:
        return None
    return sender


def _named(factory: FactoryRuntime, sender: Ticket) -> Ticket | None:
    """The receiver the chat's ticket links to, if the person named that one in the chat."""
    ref = link_of(sender)
    chat_id = _value(sender, HAND_OFF_CHAT_LABEL)
    store = factory.conversation_store
    if ref is None or chat_id is None or store is None:
        return None
    item = store.get_item(chat_id, hand_off_named_item_id(sender.id, ref[1]))
    data = getattr(item, "data", None)
    resource = getattr(data, "resource", None)
    if (
        item is None
        or item.type != "resource_event"
        or getattr(data, "event_type", None) != HAND_OFF_NAMED_EVENT
        or not isinstance(resource, dict)
        or resource.get("project_id") != ref[0]
    ):
        return None
    return factory.tickets.get_ticket(ref[0], ref[1])


def _linked(factory: FactoryRuntime, sender: Ticket) -> Ticket | None:
    """The receiver the chat's ticket links to, if the link is still one of its hand-offs."""
    named = _named(factory, sender)
    if named is not None:
        return named
    ref = link_of(sender)
    hand_off = _hand_off_of(factory, sender)
    if ref is None or hand_off is None:
        return None
    receiver = factory.tickets.get_ticket(ref[0], ref[1])
    if receiver is None or not _is_receiver(receiver, *hand_off):
        return None
    return receiver


def _board_candidates(
    factory: FactoryRuntime, board_id: str, chat_id: str, thread_id: str, since: int
) -> list[Ticket]:
    """The agent board's tickets for the chat's hand-offs filed since *since*, oldest first."""
    board = factory.project(board_id, refresh_gate=False)
    if board is None:
        return []
    stage_ids = [stage.id for stage in project_stages(factory_settings(board.config)).stages]
    found: list[Ticket] = []
    after: str | None = None
    for _ in range(_BOARD_PAGES):
        page = factory.tickets.scan_ticket_page(board_id, stage_ids, after=after)
        found += [
            ticket
            for ticket in page.items
            if ticket.created_at >= since and _is_receiver(ticket, chat_id, thread_id, board_id)
        ]
        after = page.next_cursor
        if after is None:
            break
    return sorted(found, key=lambda ticket: ticket.created_at)


def _named_number(acknowledged: str) -> int | None:
    """The task number an acknowledgement names, or ``None`` when it names none."""
    if acknowledged.startswith("T-") and acknowledged[2:].isdigit():
        return int(acknowledged[2:])
    return None


def _taken_by_others(
    factory: FactoryRuntime, sender: Ticket, chat_id: str, board_id: str
) -> set[tuple[str, str]]:
    """The receivers the chat's other hand-offs are linked to, open or closed."""
    store = factory.conversation_store
    chat = store.get_conversation(chat_id) if store is not None else None
    if chat is None:
        return set()
    taken: set[tuple[str, str]] = set()
    for other in sent_hand_offs(factory, chat, board_id):
        ref = link_of(other) if other.id != sender.id else None
        if ref is not None:
            taken.add(ref)
    return taken


# An agent filing the request may retype straight quotes as curly ones, or the other way.
_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})


def _title_key(ticket: Ticket) -> str:
    return " ".join(ticket.title.translate(_QUOTES).casefold().split()).rstrip(" .…")


def _same_request(sender: Ticket, receiver: Ticket) -> bool:
    """Whether *receiver*'s title is *sender*'s: an agent files the request it was handed as is."""
    sent, filed = _title_key(sender), _title_key(receiver)
    return bool(sent and filed) and (
        sent == filed or sent.startswith(filed) or filed.startswith(sent)
    )


def _only_hand_off(factory: FactoryRuntime, sender: Ticket, chat_id: str, board_id: str) -> bool:
    """Whether *sender* is the one task its chat ever handed to that agent."""
    store = factory.conversation_store
    chat = store.get_conversation(chat_id) if store is not None else None
    if chat is None:
        return False
    return all(other.id == sender.id for other in sent_hand_offs(factory, chat, board_id))


def _link_holds(
    factory: FactoryRuntime, sender: Ticket, receiver: Ticket, acknowledged: str | None
) -> bool:
    """Whether a link still has what made it: the receiver's reference names this hand-off,
    or the agent named the ticket, or it is the request by its title, or nothing else of the
    chat's went to that agent."""
    hand_off = _hand_off_of(factory, sender)
    # The reference is what the receiver is picked by first, so a link it made always holds;
    # otherwise the pass would drop it and link the same ticket again.
    if hand_off is not None and _references(receiver, sender, hand_off[0], hand_off[2]):
        return True
    named = _named_number(acknowledged) if acknowledged is not None else None
    if named is not None:
        return named == receiver.number
    if _same_request(sender, receiver):
        return True
    return hand_off is not None and _only_hand_off(factory, sender, hand_off[0], hand_off[2])


def _receiver_for(
    factory: FactoryRuntime, sender: Ticket, acknowledged: str | None
) -> Ticket | None:
    """The agent's ticket a chat's hand-off was filed as, once the agent has acknowledged it.

    Boards count their own numbers, so the number can't be the key: the receiver is the
    board's ticket filed from the chat, or for its thread, after the hand-off. One whose
    reference names this hand-off is taken first. Otherwise, for a request sent before
    references, only candidates without one count. When the acknowledgement names a number,
    only that candidate counts. Without one, as when the agent filed its ticket but never
    replied in the chat, a candidate no other hand-off of the chat is linked to is taken only
    when it is the one with the request's title, or the one there is when the chat handed
    that agent nothing else: the order the pass reads hand-offs in mustn't give one request
    another's ticket.
    """
    hand_off = _hand_off_of(factory, sender)
    if hand_off is None:
        return None
    chat_id, thread_id, board_id = hand_off
    candidates = _board_candidates(factory, board_id, chat_id, thread_id, sender.created_at)
    if not candidates:
        return None
    referenced = next(
        (ticket for ticket in candidates if _references(ticket, sender, chat_id, board_id)), None
    )
    if referenced is not None:
        return referenced
    # A receiver with a reference was filed for the hand-off it names, never this one.
    candidates = [ticket for ticket in candidates if reference_of(ticket) is None]
    named = _named_number(acknowledged) if acknowledged is not None else None
    if named is not None:
        return next((ticket for ticket in candidates if ticket.number == named), None)
    taken = _taken_by_others(factory, sender, chat_id, board_id)
    free = [ticket for ticket in candidates if (ticket.project_id, ticket.id) not in taken]
    titled = [ticket for ticket in free if _same_request(sender, ticket)]
    if len(titled) == 1:
        return titled[0]
    if len(free) == 1 and not titled and _only_hand_off(factory, sender, chat_id, board_id):
        return free[0]
    return None


def _actor(project: Project) -> EventActor:
    # Imported here: the failure watch imports this module to run its pass.
    from omnigent.omni_agents.failure_watch import FAILURE_WATCH_AGENT_ID

    return EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)


def _marker(kind: str) -> dict[str, Any]:
    from omnigent.omni_agents.failure_watch import MARKER_KEY, SYSTEM_ACTOR_NAME

    return {"system_actor": SYSTEM_ACTOR_NAME, MARKER_KEY: {"kind": kind}}


def is_sync_close(event: TicketEvent) -> bool:
    """Whether *event* is a sync closing a chat's ticket, which the receiver's line answers."""
    from omnigent.omni_agents.failure_watch import MARKER_KEY

    marker = event.payload.get(MARKER_KEY) if isinstance(event.payload, dict) else None
    return isinstance(marker, dict) and marker.get("kind") == _SYNCED_KIND


def _link(factory: FactoryRuntime, project: Project, sender: Ticket, receiver: Ticket) -> None:
    """Record *receiver* as *sender*'s receiving ticket, unless it already is."""
    target = (receiver.project_id, receiver.id)

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        if link_of(locked) == target:
            return TicketChange()
        return TicketChange(
            labels=[
                *_without(locked, HAND_OFF_TASK_LABEL),
                {"key": HAND_OFF_TASK_LABEL, "value": f"{target[0]}:{target[1]}"},
            ],
            payload=_marker("hand_off_linked"),
        )

    written = factory.tickets.edit_ticket(project.id, sender.id, actor=_actor(project), edit=edit)
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])


def _unlink(factory: FactoryRuntime, project: Project, sender: Ticket) -> None:
    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        if link_of(locked) is None:
            return TicketChange()
        return TicketChange(
            labels=_without(locked, HAND_OFF_TASK_LABEL), payload=_marker("hand_off_unlinked")
        )

    written = factory.tickets.edit_ticket(project.id, sender.id, actor=_actor(project), edit=edit)
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])


def _initial_stage_id(factory: FactoryRuntime, project_id: str) -> str | None:
    project = factory.project(project_id, refresh_gate=False)
    if project is None:
        return None
    return project_stages(factory_settings(project.config)).initial.id


def _genuine_progress(factory: FactoryRuntime, project_id: str, ticket_id: str) -> bool:
    """Whether a person or an agent session has done anything on the ticket since it was filed."""
    events = factory.tickets.list_events(
        project_id, ticket_id, newest_first=True, limit=_ACTIVITY_READ
    )
    return any(event.kind != "created" and not system_event(event) for event in events.items)


def _started_on(factory: FactoryRuntime, ticket: Ticket) -> bool:
    initial = _initial_stage_id(factory, ticket.project_id)
    if initial is None:
        return False
    if ticket.stage_id != initial:
        return True
    return _genuine_progress(factory, ticket.project_id, ticket.id)


def receiver_started(factory: FactoryRuntime, receiver: Ticket) -> bool:
    """Whether the receiving agent has started *receiver*.

    It has once the ticket is out of its first stage, or has genuine activity, or any of its
    children has either.
    """
    if _started_on(factory, receiver):
        return True
    family = factory.tickets.get_family(receiver.project_id, receiver.id)
    for ref in (family.children if family is not None else [])[:_CHILDREN_READ]:
        child = factory.tickets.get_ticket(ref.project_id, ref.ticket_id)
        if child is not None and _started_on(factory, child):
            return True
    return False


def linked_receiver(factory: FactoryRuntime, sender: Ticket) -> Ticket | None:
    """The receiver a chat's ticket is linked to, for the Tasks list; ``None`` when unlinked."""
    if link_of(sender) is None:
        return None
    return _linked(factory, sender)


def linked_item_refs(sender: Ticket) -> list[tuple[str, str]]:
    """The chat items :func:`linked_receiver` reads for *sender*, as (conversation, item) ids.

    The Tasks list reads them for every row at once rather than one row at a time.
    """
    ref = link_of(sender)
    if ref is None:
        return []
    refs = []
    chat_id = _value(sender, HAND_OFF_CHAT_LABEL)
    if chat_id is not None:
        refs.append((chat_id, hand_off_named_item_id(sender.id, ref[1])))
    thread_id = _value(sender, HAND_OFF_THREAD_LABEL)
    if thread_id is not None:
        refs.append((thread_id, hand_off_item_id(sender.id, thread_id)))
    return refs


#: Sub-tasks of a receiving ticket read for an open question; a few hold any real one.
ASKING_SUB_TASKS = 20


def _open_ask_ref(factory: FactoryRuntime, ticket: Ticket) -> dict[str, str] | None:
    if not _has(ticket, NEEDS_HUMAN_LABEL):
        return None
    board = factory.project(ticket.project_id, refresh_gate=False)
    if board is None:
        return None
    stage = project_stages(factory_settings(board.config)).get(ticket.stage_id)
    if stage is None or stage.is_complete:
        return None
    return {"project_id": ticket.project_id, "ticket_id": ticket.id}


def asking_of(factory: FactoryRuntime, receiver: Ticket) -> dict[str, str] | None:
    """A reference to the ticket waiting on a person for *receiver*, else ``None``.

    That is *receiver* itself or one of its open sub-tasks, since the receiving agent often
    asks on the sub-task it is working. The chat's row points at the asking ticket instead
    of repeating its question.
    """
    own = _open_ask_ref(factory, receiver)
    if own is not None:
        return own
    family = factory.tickets.get_family(receiver.project_id, receiver.id)
    if family is None:
        return None
    for ref in family.children[:ASKING_SUB_TASKS]:
        child = factory.tickets.get_ticket(ref.project_id, ref.ticket_id)
        asking = _open_ask_ref(factory, child) if child is not None else None
        if asking is not None:
            return asking
    return None


def hand_off_waiting(
    factory: FactoryRuntime,
    asking: dict[str, str],
    user_id: str | None,
    levels: Mapping[str, int],
) -> dict[str, Any] | None:
    """The ticket asking down a hand-off, as an entry its sender's task waits on.

    Only when the viewer answers its question, by *levels*: the viewer's level on each
    project they can read. Answering writes to that ticket's board, so a board they can't
    reach routes nothing to them, as for a sub-task.
    """
    level = levels.get(asking["project_id"])
    if level is None:
        return None
    try:
        board = factory.project(asking["project_id"], refresh_gate=False)
        ticket = factory.tickets.get_ticket(asking["project_id"], asking["ticket_id"])
        if board is None or ticket is None:
            return None
        ask = task_ask(factory, board, ticket)
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        # One unreadable ticket down a hand-off leaves its sender as it was, not the read broken.
        _logger.warning("Could not read a hand-off's asking ticket (%s)", type(exc).__name__)
        return None
    if ask is None or not answers(FactoryCaller(user_id, board, level), ask):
        return None
    return {
        **asking,
        "number": ticket.number,
        "title": ticket.title,
        "ask": ask.view(owner=board.user_id),
        "needs_human": needs_human(ticket.labels),
    }


def hand_off_question(
    factory: FactoryRuntime,
    sender: Ticket,
    user_id: str | None,
    level_on: Callable[[str], int | None],
) -> dict[str, Any] | None:
    """The question the ticket linked to *sender* asks the viewer, as :func:`hand_off_waiting`
    reads it with its board's name, else ``None``. *level_on* is the viewer's level on a
    project, ``None`` when they can't read it."""
    try:
        receiver = linked_receiver(factory, sender)
        asking = asking_of(factory, receiver) if receiver is not None else None
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        _logger.warning("Could not read a hand-off's receiving ticket (%s)", type(exc).__name__)
        return None
    if asking is None:
        return None
    level = level_on(asking["project_id"])
    if level is None:
        return None
    waiting = hand_off_waiting(factory, asking, user_id, {asking["project_id"]: level})
    if not waiting:
        return None
    try:
        board = factory.project(asking["project_id"], refresh_gate=False)
    except Exception as exc:  # noqa: BLE001 -- The sub-task write endpoints return this read.
        _logger.warning("Could not read a hand-off's asking board (%s)", type(exc).__name__)
        return None
    return {**waiting, "project_name": board.name} if board else None


def _level_on(
    factory: FactoryRuntime, caller: FactoryCaller, project_id: str, own_chat: bool
) -> int | None:
    """The caller's level on a board :func:`receiving_view` reads, or ``None`` when unreadable.

    The hand-off's own chat isn't a board reader of the receiving board, so it reads the
    board as its principal's own access there, with the board's gates. Any other caller
    reads it as the task's panel does.
    """
    if not own_chat:
        return readable_level(factory, caller, project_id)
    board = factory.project(project_id, refresh_gate=False)
    if board is None or not factory_enabled(board.config):
        return None
    try:
        return project_access(factory, project_id, caller.principal_id, project=board).level
    except OmnigentError:
        return None


def receiving_view(
    factory: FactoryRuntime, caller: FactoryCaller, sender: Ticket
) -> dict[str, Any] | None:
    """The state, latest update and question of the agent's ticket a chat's ticket was handed
    to, as the chat's own ticket reads it; ``None`` when it isn't linked or is finished.

    Only that one ticket is read, never the rest of its board. The hand-off's own chat reads
    it as its principal's access; any other caller reads it only where the task's panel
    shows its receiver. Its question is shown only where the caller's principal answers it,
    as the Tasks list shows it.
    """
    if link_of(sender) is None:
        return None
    current = project_stages(factory_settings(caller.project.config)).get(sender.stage_id)
    if current is None or current.is_complete:
        return None
    own_chat = caller.source_session_id is not None and caller.source_session_id == _value(
        sender, HAND_OFF_CHAT_LABEL
    )
    levels: dict[str, int | None] = {}

    def level_on(project_id: str) -> int | None:
        if project_id not in levels:
            levels[project_id] = _level_on(factory, caller, project_id, own_chat)
        return levels[project_id]

    try:
        receiver = linked_receiver(factory, sender)
        if receiver is None or level_on(receiver.project_id) is None:
            return None
        board = factory.project(receiver.project_id, refresh_gate=False)
        if board is None:
            return None
        stage = project_stages(factory_settings(board.config)).get(receiver.stage_id)
        asking = asking_of(factory, receiver)
        waiting = None
        if asking is not None:
            asking_board = factory.project(asking["project_id"], refresh_gate=False)
            level = level_on(asking["project_id"])
            if level is not None and asking_board is not None:
                found = hand_off_waiting(
                    factory, asking, caller.principal_id, {asking["project_id"]: level}
                )
                waiting = None if found is None else {**found, "project_name": asking_board.name}
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        _logger.warning("Could not read a hand-off's receiving ticket (%s)", type(exc).__name__)
        return None
    return {
        "agent": _value(sender, HANDED_OFF_LABEL),
        "project_id": receiver.project_id,
        "ticket_id": receiver.id,
        "number": receiver.number,
        "title": receiver.title,
        "stage": stage.name if stage is not None else receiver.stage_id,
        "is_complete": stage.is_complete if stage is not None else False,
        "latest_update": receiver.latest_update,
        "waiting": waiting,
    }


def _closing_stage(sender_project: Project, receiver_board: Project, stage_id: str) -> str | None:
    """The sender's end stage the receiver's end *stage_id* closes it to, or ``None`` if open."""
    receiver_stage = project_stages(factory_settings(receiver_board.config)).get(stage_id)
    if receiver_stage is None or not receiver_stage.is_complete:
        return None
    wanted = CANCELLED if receiver_stage.outcome == CANCELLED else DONE
    return next(
        (
            stage.id
            for stage in project_stages(factory_settings(sender_project.config)).stages
            if stage.is_complete and stage.outcome == wanted
        ),
        None,
    )


def _sync(
    factory: FactoryRuntime, sender_project: Project, sender: Ticket, receiver: Ticket
) -> bool:
    """Copy *receiver*'s start, and its completion, onto the open *sender*.

    The sender keeps its stage and its waiting label until the receiver finishes or is
    cancelled, when it closes with the same outcome. It doesn't mirror the receiver's stages,
    which are on another board, and it doesn't copy the receiver's ask: see asking_of.

    :returns: Whether this change closed the sender.
    """
    receiver_board = factory.project(receiver.project_id, refresh_gate=False)
    if receiver_board is None:
        return False
    receiver_stage = project_stages(factory_settings(receiver_board.config)).get(receiver.stage_id)
    finished = receiver_stage is not None and receiver_stage.is_complete
    cancelled = finished and receiver_stage is not None and receiver_stage.outcome == CANCELLED
    started = finished or receiver_started(factory, receiver)
    close = _closing_stage(sender_project, receiver_board, receiver.stage_id)
    agent = _value(sender, HANDED_OFF_LABEL) or "The agent"
    reference = f"T-{receiver.number}" if receiver.number else "its ticket"
    flag_prefixes = (
        hand_off_stall_reason(agent, 0).rsplit(" after ", 1)[0],
        hand_off_failure_reason(agent, "").rsplit(":", 1)[0],
    )
    sender_stages = project_stages(factory_settings(sender_project.config))

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        current = sender_stages.get(locked.stage_id)
        if current is None or current.is_complete:
            return TicketChange()
        stuck = _value(locked, STUCK_LABEL)
        clear_stuck = started and stuck is not None and stuck.startswith(flag_prefixes)
        if close is None and not clear_stuck:
            return TicketChange()
        text = None
        if close is not None:
            text = f"{agent} cancelled it." if cancelled else f"{agent} finished it."
        elif clear_stuck:
            text = f"{agent} started it as its {reference}."
        payload = _marker(_SYNCED_KIND)
        if text is not None:
            payload["text"] = text
        labels = _without(locked, STUCK_LABEL) if clear_stuck else None
        if close is not None:
            # The close drops the flag with its question, whether or not a start cleared it.
            labels = closing_labels(locked.labels)
            closing = sender_stages.get(close)
            if closing is not None:
                # Recorded as a move, so the task gets its completion date and reads as closed.
                payload["changes"] = {"stage_id": close}
                payload["stage"] = closing.snapshot()
                payload["previous_stage"] = current.snapshot()
        return TicketChange(
            stage_id=close,
            labels=labels,
            payload=payload,
        )

    written = factory.tickets.edit_ticket(
        sender.project_id, sender.id, actor=_actor(sender_project), edit=edit
    )
    if written is None or not written[1]:
        return False
    factory.ticket_events_written(written[0], written[1])
    closed = close is not None and written[0].stage_id == close
    if closed:
        _report_result(
            factory, sender_project, written[0], receiver_board, receiver, written[1][0]
        )
    return closed


def _report_result(
    factory: FactoryRuntime,
    sender_project: Project,
    sender: Ticket,
    receiver_board: Project,
    receiver: Ticket,
    close: TicketEvent,
) -> None:
    """Put what the receiver found on the chat's ticket its sync just closed, as its latest update.

    Written after the close, so it is the ticket's newest entry. The chat already has the
    receiver's done line, so the comment wakes no one. A failure is logged: the close stands.
    """
    from omnigent.omni_agents.filed_reports import report_event_id, write_report
    from omnigent.server.auth import LEVEL_READ

    # The result is copied for good onto the chat's board, so only while its owner can
    # still read the board it comes from.
    try:
        level = project_access(
            factory, receiver_board.id, sender_project.user_id, project=receiver_board
        ).level
    except OmnigentError:
        return
    if not factory_enabled(receiver_board.config) or (level or 0) < LEVEL_READ:
        return
    stage = project_stages(factory_settings(receiver_board.config)).get(receiver.stage_id)
    cancelled = stage is not None and stage.outcome == CANCELLED
    agent = _value(sender, HANDED_OFF_LABEL) or receiver_board.name
    reference = f", as its T-{receiver.number}" if receiver.number else ""
    verb = "cancelled" if cancelled else "finished"
    try:
        write_report(
            factory,
            receiver_board,
            receiver,
            sender_project,
            sender,
            intro=f"{agent} {verb} the work handed to it for this task{reference}.",
            cancelled=cancelled,
            stage_id=receiver.stage_id,
            audience="human",
            system_actor=HAND_OFF_REPORT_ACTOR_NAME,
            event_id=report_event_id(sender.project_id, receiver.id, receiver.stage_id, close.id),
            latest_prefix=f"{agent} {verb} it: ",
            notify=False,
        )
    except Exception:
        _logger.warning("Could not copy a hand-off's result to its chat's task", exc_info=True)


def sync_hand_off(
    factory: FactoryRuntime,
    project: Project,
    sender: Ticket,
    acknowledged: str | None,
) -> tuple[Ticket | None, bool]:
    """Link a chat's hand-off ticket to its receiver if one is found for it, then sync.

    This is the fallback on each failure-watch pass. It also links and heals a ticket recorded
    before the link existed.

    :returns: The linked receiver, or ``None`` when there is none, and whether this sync closed
        the chat's ticket.
    """
    named = _named(factory, sender)
    if named is not None:
        # The person said which ticket it is, so no guess or later acknowledgement undoes it.
        return named, _sync(factory, project, sender, named)
    receiver = _linked(factory, sender)
    if receiver is not None and not _link_holds(factory, sender, receiver, acknowledged):
        # Linked by an earlier, looser guess to another request's ticket: drop it and look again.
        _unlink(factory, project, sender)
        receiver = None
    if receiver is None:
        receiver = _receiver_for(factory, sender, acknowledged)
        if receiver is None:
            return None, False
        _link(factory, project, sender, receiver)
    return receiver, _sync(factory, project, sender, receiver)


def receives_hand_off(factory: FactoryRuntime, receiver: Ticket, sender: Ticket) -> bool:
    """Whether *receiver* was filed for *sender*'s request, delivered to its board.

    The reference alone is only a claim: the labels are writable from the board.
    """
    hand_off = _hand_off_of(factory, sender)
    if hand_off is None:
        return False
    chat_id, _thread_id, board_id = hand_off
    return _references(receiver, sender, chat_id, board_id)


def link_by_reference(factory: FactoryRuntime, receiver: Ticket) -> Ticket | None:
    """Link the chat's ticket a just-filed *receiver*'s reference names, then sync it.

    Nothing is linked for a reference to a request the server didn't deliver to the
    receiver's board for its asking chat, or for a chat's ticket already linked elsewhere.

    :returns: The chat's ticket linked, or ``None``.
    """
    ref = reference_of(receiver)
    if ref is None:
        return None
    sender = factory.tickets.get_ticket(ref[0], ref[1])
    hand_off = _hand_off_of(factory, sender) if sender is not None else None
    if sender is None or hand_off is None:
        return None
    chat_id, _thread_id, board_id = hand_off
    if not _references(receiver, sender, chat_id, board_id):
        return None
    current = _linked(factory, sender)
    if current is not None and current.id != receiver.id:
        return None
    project = factory.project(sender.project_id, refresh_gate=False)
    if project is None:
        return None
    _link(factory, project, sender, receiver)
    _sync(factory, project, sender, receiver)
    return sender


def named_receiver(factory: FactoryRuntime, sender: Ticket) -> Ticket | None:
    """The receiver the person named for *sender* in their chat; ``None`` when they didn't."""
    return _named(factory, sender)


def link_as_named(
    factory: FactoryRuntime, project: Project, sender: Ticket, receiver: Ticket, person: str
) -> bool:
    """Link *sender* to the *receiver* the person named for it in their chat, then sync.

    The record goes in the chat the hand-off was sent from, where nothing on the board can
    write it. The caller checks *receiver* is on the agent's board and was filed after it.

    :returns: Whether the sync closed *sender*.
    """
    from omnigent.entities import NewConversationItem
    from omnigent.entities.conversation import ResourceEventData

    chat_id = _value(sender, HAND_OFF_CHAT_LABEL)
    store = factory.conversation_store
    if chat_id is None or store is None:
        raise ValueError("the task wasn't handed off from a chat")
    stable_id = hand_off_named_item_id(sender.id, receiver.id)
    store.append(
        chat_id,
        [
            NewConversationItem(
                type="resource_event",
                stable_id=stable_id,
                response_id="hand_off_named_" + stable_id,
                data=ResourceEventData(
                    event_type=HAND_OFF_NAMED_EVENT,
                    resource_id=receiver.id,
                    resource_type="hand_off",
                    resource={
                        "project_id": receiver.project_id,
                        "ticket_id": sender.id,
                        "named_by": person,
                    },
                ),
            )
        ],
    )
    _link(factory, project, sender, receiver)
    linked = factory.tickets.get_ticket(sender.project_id, sender.id)
    return _sync(factory, project, linked or sender, receiver)


def sync_from_event(factory: FactoryRuntime, board: Project, event: TicketEvent) -> None:
    """Copy a receiving agent's completion onto the chat's ticket it is linked to, on its event.

    Runs for each event on an agent board, and does nothing for tickets no chat asked for or
    for hand-offs not yet linked, which the failure watch's pass links.
    A failure is logged and not retried: the failure watch's pass copies the same state.
    """
    if event.kind == "created" or not is_agent_board(board):
        return
    try:
        _sync_from_event(factory, board, event)
    except Exception:
        _logger.warning("Could not copy a hand-off's state to its chat's task", exc_info=True)


def _sync_from_event(factory: FactoryRuntime, board: Project, event: TicketEvent) -> None:
    receiver = factory.tickets.get_ticket(board.id, event.ticket_id)
    store = factory.conversation_store
    asker_id = _value(receiver, ASKED_BY_LABEL) if receiver is not None else None
    if receiver is None or store is None or asker_id is None:
        return
    chat = store.get_conversation(asker_id)
    if chat is None or not chat.project_id:
        return
    sender_board = factory.project(chat.project_id, refresh_gate=False)
    if sender_board is None:
        return
    for sender in open_hand_offs(factory, chat, board.id):
        linked = _linked(factory, sender)
        if linked is None or linked.id != receiver.id:
            continue
        _sync(factory, sender_board, sender, receiver)
