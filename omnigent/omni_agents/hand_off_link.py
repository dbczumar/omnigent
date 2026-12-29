"""Keep an Omni chat's hand-off ticket in step with the ticket its receiving agent filed.

The receiving agent files its own ticket on its board, labeled with the chat that asked
(ASKED_BY_LABEL), and replies with its number. Once that reply names the number, the chat's
ticket records the receiver's ticket as ``project:ticket`` under HAND_OFF_TASK_LABEL. That
survives the cross-project related_ids drop. From then on the receiver's stage, ask and
completion are copied onto the chat's ticket: on the receiver's own event path, and on each
failure-watch pass as a fallback, which also links and heals tickets recorded before this.

Only a ticket on the agent's own board, filed from or for the chat's hand-off, is ever
linked or read, since the labels are writable from the board.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from omnigent.factory.milestones import STUCK_LABEL
from omnigent.factory.stages import CANCELLED, DONE, project_stages, review_stage
from omnigent.factory.stall import HANDED_OFF_LABEL, NEEDS_HUMAN_LABEL, WAITING_LABEL, system_event
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_THREAD_LABEL,
    hand_off_failure_reason,
    hand_off_progress,
    hand_off_stall_reason,
    open_hand_offs,
)
from omnigent.planes.project_records import EventActor, TicketChange, factory_settings

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.planes.project_records import Ticket, TicketEvent

_logger = logging.getLogger(__name__)

#: On a chat's ticket: the receiving agent's ticket for it, as ``project:ticket``.
HAND_OFF_TASK_LABEL = "omni-via-task"
#: On a chat's ticket: a person's ask that was copied from the receiver, so it's cleared with it.
RECEIVER_ASK_LABEL = "omni-via-ask"
#: The stage id a board's in-progress stage has by default, read when the name doesn't say.
_IN_PROGRESS_STAGE_ID = "in_progress"
#: Recent events read to tell a ticket has genuine activity on it.
_ACTIVITY_READ = 20
#: Children of a receiver read to tell whether any has started.
_CHILDREN_READ = 20


def _value(ticket: Ticket, key: str) -> str | None:
    return next(
        (label.get("value") or None for label in ticket.labels if label.get("key") == key), None
    )


def _has(ticket: Ticket, key: str) -> bool:
    return any(label.get("key") == key for label in ticket.labels)


def _without(ticket: Ticket, *keys: str) -> list[dict[str, str]]:
    return [dict(label) for label in ticket.labels if label.get("key") not in keys]


def link_of(ticket: Ticket) -> tuple[str, str] | None:
    """The receiving agent's ticket a chat's ticket is linked to, as (project id, ticket id)."""
    value = _value(ticket, HAND_OFF_TASK_LABEL)
    if value is None:
        return None
    project_id, _, ticket_id = value.partition(":")
    return (project_id, ticket_id) if project_id and ticket_id else None


def _is_receiver(receiver: Ticket, chat_id: str, thread_id: str, board_id: str) -> bool:
    """Whether *receiver* is the agent board's ticket for a hand-off from *chat_id*.

    Filed from that chat, or recorded for the thread the chat handed it to.
    """
    return receiver.project_id == board_id and (
        _value(receiver, ASKED_BY_LABEL) == chat_id
        or _value(receiver, HAND_OFF_CHAT_LABEL) == thread_id
    )


def _hand_off_of(factory: FactoryRuntime, sender: Ticket) -> tuple[str, str, str] | None:
    """The (chat, thread, agent board) a chat's hand-off ticket was sent with, if it was."""
    chat_id = _value(sender, HAND_OFF_CHAT_LABEL)
    thread_id = _value(sender, HAND_OFF_THREAD_LABEL)
    store = factory.conversation_store
    if chat_id is None or thread_id is None or store is None:
        return None
    thread = store.get_conversation(thread_id)
    if thread is None or not thread.project_id:
        return None
    return chat_id, thread_id, thread.project_id


def _linked(factory: FactoryRuntime, sender: Ticket) -> Ticket | None:
    """The receiver the chat's ticket links to, if the link is still one of its hand-offs."""
    ref = link_of(sender)
    hand_off = _hand_off_of(factory, sender)
    if ref is None or hand_off is None:
        return None
    receiver = factory.tickets.get_ticket(ref[0], ref[1])
    if receiver is None or not _is_receiver(receiver, *hand_off):
        return None
    return receiver


def _acknowledged(
    factory: FactoryRuntime, sender: Ticket, acknowledged: str | None
) -> Ticket | None:
    """The receiver the hand-off's acknowledgement names, if it is one of the hand-off's."""
    hand_off = _hand_off_of(factory, sender)
    if hand_off is None or not acknowledged or not acknowledged[2:].isdigit():
        return None
    receiver = factory.tickets.get_ticket_by_number(hand_off[2], int(acknowledged[2:]))
    if receiver is None or not _is_receiver(receiver, *hand_off):
        return None
    return receiver


def _actor(project: Project) -> EventActor:
    # Imported here: the failure watch imports this module to run its pass.
    from omnigent.omni_agents.failure_watch import FAILURE_WATCH_AGENT_ID

    return EventActor(user_id=project.user_id, agent_id=FAILURE_WATCH_AGENT_ID)


def _marker(kind: str) -> dict[str, Any]:
    from omnigent.omni_agents.failure_watch import MARKER_KEY, SYSTEM_ACTOR_NAME

    return {"system_actor": SYSTEM_ACTOR_NAME, MARKER_KEY: {"kind": kind}}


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


def _target_stage(sender_project: Project, receiver_board: Project, stage_id: str) -> str | None:
    """The sender's stage that mirrors the receiver's *stage_id*, or ``None`` to leave it be.

    An end stage maps to the sender's end stage with the same outcome; the review stage to
    the sender's review stage; any other stage after the first to its in-progress stage.
    """
    sender_settings = factory_settings(sender_project.config)
    sender_stages = project_stages(sender_settings)
    receiver_settings = factory_settings(receiver_board.config)
    receiver_stages = project_stages(receiver_settings)
    stage = receiver_stages.get(stage_id)
    if stage is None:
        return None
    if stage.is_complete:
        wanted = CANCELLED if stage.outcome == CANCELLED else DONE
        return next(
            (s.id for s in sender_stages.stages if s.is_complete and s.outcome == wanted), None
        )
    if stage.id == receiver_stages.initial.id:
        return None
    review = review_stage(receiver_settings, receiver_stages)
    if review is not None and stage.id == review.id:
        mirrored = review_stage(sender_settings, sender_stages)
        return mirrored.id if mirrored is not None else None
    return next(
        (
            s.id
            for s in sender_stages.stages
            if not s.is_complete
            and (s.id == _IN_PROGRESS_STAGE_ID or s.name.casefold() == "in progress")
        ),
        None,
    )


def _sync(
    factory: FactoryRuntime, sender_project: Project, sender: Ticket, receiver: Ticket
) -> None:
    """Copy *receiver*'s stage, ask, start and completion onto the open *sender*.

    Writes one ticket change, with at most one plain activity line: the first of finished,
    asked, or started that this change makes true. Nothing is written when the sender
    already shows the receiver's state, so a repeated pass writes nothing.
    """
    receiver_board = factory.project(receiver.project_id, refresh_gate=False)
    if receiver_board is None:
        return
    receiver_stages = project_stages(factory_settings(receiver_board.config))
    receiver_stage = receiver_stages.get(receiver.stage_id)
    finished = receiver_stage is not None and receiver_stage.is_complete
    asking = not finished and _has(receiver, NEEDS_HUMAN_LABEL)
    started = receiver_started(factory, receiver)
    target = _target_stage(sender_project, receiver_board, receiver.stage_id)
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
        move = target if target is not None and target != locked.stage_id else None
        stuck = _value(locked, STUCK_LABEL)
        clear_stuck = started and stuck is not None and stuck.startswith(flag_prefixes)
        drop: set[str] = set()
        if started and _has(locked, WAITING_LABEL):
            drop.add(WAITING_LABEL)
        if clear_stuck:
            drop.add(STUCK_LABEL)
        mirrored = _has(locked, RECEIVER_ASK_LABEL)
        ask_new = asking and not _has(locked, NEEDS_HUMAN_LABEL)
        if mirrored and not asking:
            drop.update({RECEIVER_ASK_LABEL, NEEDS_HUMAN_LABEL})
        labels = _without(locked, *drop)
        if ask_new:
            labels += [
                {"key": NEEDS_HUMAN_LABEL, "value": ""},
                {"key": RECEIVER_ASK_LABEL, "value": reference},
            ]
        if move is None and labels == locked.labels:
            return TicketChange()
        text = None
        if finished:
            text = f"{agent} finished it."
        elif ask_new:
            text = f"{agent} needs a person's answer on its {reference}."
        elif started and (
            _has(locked, WAITING_LABEL)
            or clear_stuck
            or (move is not None and locked.stage_id == sender_stages.initial.id)
        ):
            text = f"{agent} started it as its {reference}."
        payload = _marker("hand_off_synced")
        if text is not None:
            payload["text"] = text
        return TicketChange(
            stage_id=move,
            labels=labels if labels != locked.labels else None,
            payload=payload,
        )

    written = factory.tickets.edit_ticket(
        sender.project_id, sender.id, actor=_actor(sender_project), edit=edit
    )
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])


def sync_hand_off(
    factory: FactoryRuntime,
    project: Project,
    sender: Ticket,
    acknowledged: str | None,
) -> Ticket | None:
    """Link a chat's hand-off ticket to its receiver if the acknowledgement names it, then sync.

    This is the fallback on each failure-watch pass. It also links and heals a ticket recorded
    before the link existed, since its acknowledgement and the receiver still name each other.

    :returns: The linked receiver, or ``None`` when there is none.
    """
    receiver = _linked(factory, sender)
    if receiver is None:
        receiver = _acknowledged(factory, sender, acknowledged)
        if receiver is None:
            return None
        _link(factory, project, sender, receiver)
    _sync(factory, project, sender, receiver)
    return receiver


def sync_from_event(factory: FactoryRuntime, board: Project, event: TicketEvent) -> None:
    """Copy a receiving agent's ticket state onto the chats' tickets it answers, on its event.

    Runs for each event on an agent board, and does nothing for tickets no chat asked for.
    A failure is logged and not retried: the failure watch's pass copies the same state.
    """
    if event.kind == "created":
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
        ref = link_of(sender)
        if ref is not None and ref != (receiver.project_id, receiver.id):
            continue
        if ref is None:
            # Linked only once the chat's reply names this ticket's number.
            _, acknowledged = hand_off_progress(store, sender)
            named = _acknowledged(factory, sender, acknowledged)
            if named is None or named.id != receiver.id:
                continue
            _link(factory, sender_board, sender, named)
        _sync(factory, sender_board, sender, receiver)
