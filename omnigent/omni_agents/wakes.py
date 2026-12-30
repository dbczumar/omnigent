"""Which ticket events on an Omni Agent's board wake a session at once.

On an agent's board, events wake sessions; the board scanner is only a backstop.
The agent's coordinator (the router) is long-lived but light, so only what needs it now
wakes it at once, and everything else it hears comes in the router's digest, at most
once every ten minutes:

- **urgent**, delivered at once: a new ticket, even one an agent filed; a question for the
  coordinator (an ask, or a comment that ``@``-mentions it); a label edit that leaves a
  ticket assigned to the coordinator, which nothing else would start; a ``needs-human``
  raise; a final update, because the coordinator is often waiting on that worker to answer the
  person; a ticket placed under another project's ticket, which must report to that
  project's Lead; and anything on an Urgent ticket (see :func:`is_urgent_ticket`);
- everything else waits for the digest, which also backstops a wake that was missed. That
  includes label and stage moves, one into an end stage too, so several of them on
  different tickets arrive as one turn.

Another session's comment on a ticket wakes the ticket's worker at once (see
``FactoryNotifications._plan``); workers are always woken at once.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, Literal

from omnigent.factory.identity_store import identity_key
from omnigent.factory.priority import PRIORITY_NONE, PRIORITY_URGENT
from omnigent.factory.signoffs import label_values
from omnigent.factory.stall import NEEDS_HUMAN_LABEL, assignee_role
from omnigent.omni_agents import agent_block
from omnigent.planes.project_records import parent_on_another_project

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.planes.project_records import PendingNotification, TicketEvent

WakeUrgency = Literal["urgent", "routine"]

#: The label that marks a ticket's priority; ``priority: urgent`` makes it Urgent.
PRIORITY_LABEL = "priority"
URGENT_PRIORITY = "urgent"


def is_agent_board(project: Project) -> bool:
    """Whether *project* is an Omni Agent's board."""
    return agent_block(project.config) is not None


def is_urgent_ticket(labels: Iterable[Mapping[str, Any]], priority: int = PRIORITY_NONE) -> bool:
    """Whether a ticket is Urgent: its priority field is Urgent, or, as a fallback for tickets
    that still carry them, a ``priority: urgent`` or bare ``urgent`` label."""
    if priority == PRIORITY_URGENT:
        return True
    values = {key.lower(): value for key, value in label_values(labels).items()}
    return (
        values.get(PRIORITY_LABEL, "").strip().lower() == URGENT_PRIORITY
        or values.get(URGENT_PRIORITY) == ""
    )


def coordinator_wake(
    project: Project,
    event: TicketEvent | PendingNotification,
    *,
    ticket_labels: Iterable[Mapping[str, Any]] | None = None,
    ticket_priority: int | None = None,
    mentions_coordinator: bool = False,
    coordinator_id: str | None = None,
) -> WakeUrgency | None:
    """How urgently an agent's *event* on an agent's board wakes the coordinator, or
    ``None`` when it waits for the digest as it does on other boards.

    *ticket_labels* are
    the ticket's current labels and *ticket_priority* its stored priority level, and
    *mentions_coordinator* whether a comment ``@``-mentions the coordinator, and
    *coordinator_id* the coordinator's role id; without them only the event itself is read.
    """
    if not is_agent_board(project):
        return None
    if event.kind == "created":
        return "urgent"
    if (ticket_labels is not None or ticket_priority is not None) and is_urgent_ticket(
        ticket_labels or (), ticket_priority or PRIORITY_NONE
    ):
        return "urgent"
    # A pending notification carries no payload; only a read event can show its content.
    payload = getattr(event, "payload", None) or {}
    if event.kind == "comment":
        finished = payload.get("final") is True
        return "urgent" if payload.get("ask") or finished or mentions_coordinator else None
    if event.kind != "updated":
        return None
    if parent_on_another_project(event) is not None:
        return "urgent"
    changes = payload.get("changes")
    if not isinstance(changes, dict):
        return None
    labels = changes.get("labels")
    if (
        coordinator_id is not None
        and isinstance(labels, list)
        and not getattr(event, "label_routine", False)
        and identity_key(assignee_role(labels) or None) == identity_key(coordinator_id)
    ):
        return "urgent"
    # Only the raise itself is urgent: a label edit on a ticket already waiting on a person,
    # such as a reassignment, leaves the question as it was.
    raised = getattr(event, "needs_human_raised", None)
    if raised is None:
        # Written before raises were recorded: any edit that leaves the label counts.
        raised = (
            isinstance(labels, list)
            and not getattr(event, "label_routine", False)
            and NEEDS_HUMAN_LABEL in label_values(labels)
        )
    return "urgent" if raised else None


def wakes_now(urgency: WakeUrgency | None) -> bool:
    """Whether a coordinator wake of *urgency* is delivered now rather than in the digest."""
    return urgency == "urgent"
