"""A ticket's wait ends by itself: its time passes, or the ticket it waits on is done.

The notification path clears the waits on a ticket the moment it reaches a complete stage,
and the failure watch's pass clears them on a timer. Both go through
:func:`clear_wait_if_ended`, whose write is under the ticket's lock, so a wait clears once
however many of them see the end.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from omnigent.factory.stages import Stages
from omnigent.factory.stall import WAITING_LABEL, parse_wait, wait_ticket_number
from omnigent.planes.project_records import EventActor, Ticket, TicketChange, TicketEvent

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

#: The payload key whose value is why the wait ended; a worker is woken on it.
WAIT_CLEARED_KEY = "wait_cleared"
WAIT_ACTOR_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:factory-waits").hex
_SYSTEM_ACTOR_NAME = "factory-waits"
#: Pages of a project's open tickets read for waits that a finished ticket may end.
_PAGES_PER_RELEASE = 20


def _waiting_value(labels: Sequence[dict[str, Any]]) -> str | None:
    return next(
        (label.get("value", "") for label in labels if label.get("key") == WAITING_LABEL), None
    )


def wait_cleared_reason(
    factory: FactoryRuntime, project_id: str, ticket: Ticket, stages: Stages, now: float
) -> str | None:
    """Why *ticket*'s wait is over, or ``None`` while it still holds or has no wait to end."""
    wait = parse_wait(ticket.labels)
    if wait is not None:
        return "its time has passed" if wait[1] <= now else None
    raw = _waiting_value(ticket.labels)
    number = wait_ticket_number(raw) if raw is not None else None
    if number is None:
        return None
    blocker = factory.tickets.get_ticket_by_number(project_id, number)
    stage = stages.get(blocker.stage_id) if blocker is not None else None
    if stage is None or not stage.is_complete:
        return None
    return f"T-{number} is done"


def clear_wait_if_ended(
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    stages: Stages,
    now: float,
) -> tuple[Ticket, list[TicketEvent]] | None:
    """Clear *ticket*'s wait when it has ended, with one activity line.

    Returns the ticket and the events the clearing wrote, or ``None`` when nothing was
    cleared. The line is an ordinary ticket event, so the notification path wakes the
    ticket's worker for it as it does for a priority change.
    """
    reason = wait_cleared_reason(factory, project.id, ticket, stages, now)
    if reason is None:
        return None
    raw = _waiting_value(ticket.labels)

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        # Under the ticket's lock: a wait already cleared or replaced is left alone.
        if _waiting_value(locked.labels) != raw:
            return TicketChange()
        labels = [label for label in locked.labels if label.get("key") != WAITING_LABEL]
        return TicketChange(
            labels=labels,
            payload={
                "text": f"No longer waiting: {reason}",
                "system_actor": _SYSTEM_ACTOR_NAME,
                "changes": {"labels": labels},
                WAIT_CLEARED_KEY: reason,
            },
        )

    actor = EventActor(user_id=project.user_id, agent_id=WAIT_ACTOR_ID)
    written = factory.tickets.edit_ticket(project.id, ticket.id, actor=actor, edit=edit)
    if written is None or not written[1]:
        return None
    factory.ticket_events_written(written[0], written[1])
    return written


def release_waits(
    factory: FactoryRuntime, project: Project, stages: Stages, now: float
) -> list[tuple[Ticket, list[TicketEvent]]]:
    """End every wait in *project* that has ended, with the writes that ended them."""
    open_ids = [stage.id for stage in stages.stages if not stage.is_complete]
    if not open_ids:
        return []
    cleared: list[tuple[Ticket, list[TicketEvent]]] = []
    after = None
    for _ in range(_PAGES_PER_RELEASE):
        page = factory.tickets.scan_ticket_page(project.id, open_ids, after=after)
        for ticket in page.items:
            if _waiting_value(ticket.labels) is None:
                continue
            written = clear_wait_if_ended(factory, project, ticket, stages, now)
            if written is not None:
                cleared.append(written)
        after = page.next_cursor
        if after is None:
            break
    return cleared
