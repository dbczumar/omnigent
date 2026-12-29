"""Which ticket events on an Omni Agent's board wake a session at once.

On an agent's board, events wake sessions; the board scanner is only a backstop:

- a new ticket, even one an agent filed, wakes the agent's coordinator (the router);
- a ticket moved into an end stage wakes the coordinator, so it hears the worker finished;
- another session's comment on a ticket wakes the ticket's worker (see
  ``FactoryNotifications._plan``).

Elsewhere an agent's event waits for the router's background digest. Each coordinator wake
is ``urgent`` or ``routine`` so routine ones can later be batched while urgent ones still
go out at once; workers are always woken at once.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

from omnigent.factory.stages import project_stages
from omnigent.omni_agents import agent_block

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.ticket_store import PendingNotification, TicketEvent

WakeUrgency = Literal["urgent", "routine"]


def is_agent_board(project: Project) -> bool:
    """Whether *project* is an Omni Agent's board."""
    return agent_block(project.config) is not None


def coordinator_wake(
    project: Project, event: TicketEvent | PendingNotification, settings: Mapping[str, Any]
) -> WakeUrgency | None:
    """How urgently an agent's *event* on an agent's board wakes the coordinator, or
    ``None`` when it waits for the digest as it does on other boards.

    *settings* are the project's Factory settings, for its stages.
    """
    if not is_agent_board(project):
        return None
    if event.kind == "created":
        return "urgent"
    if event.kind != "updated":
        return None
    # A pending notification carries no payload; only a read event can show its move.
    payload = getattr(event, "payload", None) or {}
    changes = payload.get("changes")
    stage_id = changes.get("stage_id") if isinstance(changes, dict) else None
    if not isinstance(stage_id, str):
        return None
    stage = project_stages(settings).get(stage_id)
    return "routine" if stage is not None and stage.is_complete else None


def wakes_now(urgency: WakeUrgency | None) -> bool:
    """Whether a coordinator wake of *urgency* is delivered now rather than in the digest."""
    return urgency is not None
