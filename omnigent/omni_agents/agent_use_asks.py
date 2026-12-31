"""Asking a person before an agent hands work to one of the owner's agents it has no link to.

An agent made from another agent's instructions names that agent's real team, so picking
one of those agents isn't left to the agent. Its back office asks on the task it works
instead: one question per target, routed to the agent's owner and Managers, and nothing
touches the target's board meanwhile. A person's "Allow" records the link, so the same pair
never asks again; "Don't allow" ends it. The person must manage the target too, as picking
it in their own turn would need.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from omnigent.factory.asks import ASK_EVENT, ASK_RESPONDERS_MAX
from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL, label_values
from omnigent.planes.project_records import EventActor, Ticket, TicketChange
from omnigent.server.auth import LEVEL_MANAGE

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

#: On a task whose back office asked: the id of the agent the question is about.
AGENT_USE_ASK_LABEL = "agent-use-ask"
ALLOW = "Allow"
DONT_ALLOW = "Don't allow"
#: Comments read back for the person's answer.
_ANSWER_EVENTS_READ = 50

Answer = Literal["allow", "deny"]


def ask_question(board: Project, target: Project) -> str:
    return (
        f"Let {board.name} hand work to {target.name}? {board.name} has no link to "
        f"{target.name} yet: it didn't make {target.name}, and {target.name} doesn't take its "
        f"work. {ALLOW} records the link, so it won't ask again."
    )


def raise_ask(
    factory: FactoryRuntime,
    board: Project,
    ticket_id: str,
    target: Project,
    *,
    session_id: str,
    responders: list[str],
) -> bool:
    """Ask on the task once about *target*; ``False`` when it can't, because another
    question is open on it. An open ask about *target* already counts as asked."""
    question = ask_question(board, target)
    blocked = False

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        nonlocal blocked
        values = label_values(locked.labels)
        if NEEDS_HUMAN_LABEL in values:
            blocked = values.get(AGENT_USE_ASK_LABEL) != target.id
            return TicketChange()
        labels = [label for label in locked.labels if label.get("key") != AGENT_USE_ASK_LABEL] + [
            {"key": AGENT_USE_ASK_LABEL, "value": target.id},
            {"key": NEEDS_HUMAN_LABEL, "value": question[:200]},
        ]
        return TicketChange(
            labels=labels,
            events=[
                (
                    ASK_EVENT,
                    {
                        "reason": "question",
                        "responders": list(dict.fromkeys(r for r in responders if r))[
                            :ASK_RESPONDERS_MAX
                        ],
                        "question": question,
                        "options": [ALLOW, DONT_ALLOW],
                    },
                )
            ],
        )

    # As the asking session, so the person's answer goes back to it.
    written = factory.tickets.edit_ticket(
        board.id, ticket_id, actor=EventActor(session_id=session_id), edit=edit
    )
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])
    return not blocked


def answer(
    factory: FactoryRuntime, board: Project, ticket_id: str, target: Project
) -> Answer | None:
    """The answer a person who manages *target* gave to the task's ask about it, if any."""
    ticket = factory.tickets.get_ticket(board.id, ticket_id)
    if ticket is None:
        return None
    values = label_values(ticket.labels)
    if values.get(AGENT_USE_ASK_LABEL) != target.id or NEEDS_HUMAN_LABEL in values:
        return None
    page = factory.tickets.list_events(
        board.id, ticket_id, newest_first=True, limit=_ANSWER_EVENTS_READ
    )
    for event in page.items:
        if event.kind != "comment" or not event.payload.get("cleared_needs_human"):
            continue
        person = event.actor.user_id
        if event.actor.session_id is not None or person is None:
            return None
        if (factory.project_level(target, person) or 0) < LEVEL_MANAGE:
            return None
        text = str(event.payload.get("text") or "").strip().rstrip(".").casefold()
        if text == ALLOW.casefold():
            return "allow"
        if text == DONT_ALLOW.casefold():
            return "deny"
        return None
    return None


def clear_ask(factory: FactoryRuntime, board: Project, ticket_id: str, session_id: str) -> None:
    """Drop the task's marker once its answer was acted on."""

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        if AGENT_USE_ASK_LABEL not in label_values(locked.labels):
            return TicketChange()
        return TicketChange(
            labels=[label for label in locked.labels if label.get("key") != AGENT_USE_ASK_LABEL]
        )

    written = factory.tickets.edit_ticket(
        board.id, ticket_id, actor=EventActor(session_id=session_id), edit=edit
    )
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])
