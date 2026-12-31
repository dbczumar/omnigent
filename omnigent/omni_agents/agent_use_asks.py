"""Asking a person before an agent hands work to one of the owner's agents it has no link to.

An agent made from another agent's instructions names that agent's real team, so picking
one of those agents isn't left to the agent. Its back office asks on the task it works
instead: one question per target, routed to the agent's owner and Managers, and nothing
touches the target's board meanwhile. A person's "Allow" records the link, so the same pair
never asks again; "Don't allow" ends it for the task. The person must manage the target too,
as picking it in their own turn would need, so only such people are asked.

The answer is read from the events: the first person's comment that cleared the ask event
naming the target. The marker label only shows which question is open.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, Literal

from omnigent.factory.asks import ASK_EVENT, ASK_RESPONDERS_MAX
from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL, label_values
from omnigent.planes.project_records import EventActor, Ticket, TicketChange
from omnigent.server.auth import LEVEL_MANAGE

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.planes.project_records import TicketEvent

#: On a task whose back office asked: the id of the agent the question is about.
AGENT_USE_ASK_LABEL = "agent-use-ask"
ALLOW = "Allow"
DONT_ALLOW = "Don't allow"
#: Events read per page while looking back for the ask and the person's answer.
_ANSWER_PAGE = 100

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
                        "target": target.id,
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
    """The answer a person who manages *target* gave to the task's latest ask about it."""
    # Newest first: a comment counts for the ask before it, until another ask intervenes.
    reply: str | None = None
    for event in _newest_first(factory, board.id, ticket_id):
        if event.kind == ASK_EVENT:
            if event.payload.get("target") == target.id:
                return _verdict(reply)
            reply = None
            continue
        if event.kind != "comment" or not event.payload.get("cleared_needs_human"):
            continue
        person = event.actor.user_id
        if event.actor.session_id is not None or person is None:
            continue
        if (factory.project_level(target, person) or 0) < LEVEL_MANAGE:
            continue
        reply = str(event.payload.get("text") or "")
    return None


def _newest_first(
    factory: FactoryRuntime, project_id: str, ticket_id: str
) -> Iterator[TicketEvent]:
    """Every event of the task, newest first, a page at a time: an old ask still counts."""
    after: str | None = None
    while True:
        page = factory.tickets.list_events(
            project_id, ticket_id, after=after, newest_first=True, limit=_ANSWER_PAGE
        )
        yield from page.items
        after = page.next_cursor
        if not after or not page.items:
            return


#: The prefix the ticket panel's one-click choice has posted an option under.
_CHOICE_PREFIX = "decision:"


def _verdict(reply: str | None) -> Answer | None:
    text = (reply or "").strip().rstrip(".").casefold()
    if text.startswith(_CHOICE_PREFIX):
        text = text.removeprefix(_CHOICE_PREFIX).strip()
    if text == ALLOW.casefold():
        return "allow"
    if text == DONT_ALLOW.casefold():
        return "deny"
    return None


def clear_ask(
    factory: FactoryRuntime, board: Project, ticket_id: str, target: Project, session_id: str
) -> None:
    """Drop the task's marker for *target* once its answer was acted on."""

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        values = label_values(locked.labels)
        if values.get(AGENT_USE_ASK_LABEL) != target.id or NEEDS_HUMAN_LABEL in values:
            return TicketChange()
        return TicketChange(
            labels=[label for label in locked.labels if label.get("key") != AGENT_USE_ASK_LABEL]
        )

    written = factory.tickets.edit_ticket(
        board.id, ticket_id, actor=EventActor(session_id=session_id), edit=edit
    )
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])
