"""A ``waiting`` label on another ticket ends by itself when that ticket finishes, or for
a wait on its question, when that question is answered.

A wait on a GitHub branch's head ends once the board scan reads the branch at a commit
descending from the wait's, so a worker blocked by a broken branch wakes for any fix that
lands there, and a stale read of an older head never ends it.

The notification path clears these waits the moment the blocker reaches a complete stage,
and the board scan's timer clears them on every board. Both go through
:func:`clear_wait_if_ended`, whose write is under the ticket's lock, so a wait clears once
however many of them see the end. A timed wait isn't cleared here: the board scan reminds
its setter when it is due, and the setter replaces the label.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from omnigent.factory.asks import ASK_EVENT, QUESTION, needs_human, open_ask
from omnigent.factory.stages import CANCELLED, Stages, project_stages
from omnigent.factory.stall import (
    WAITING_LABEL,
    BranchWait,
    DeployWait,
    wait_branch,
    wait_deploy,
    wait_question_number,
    wait_ticket_number,
)
from omnigent.planes.project_records import EventActor, Ticket, TicketChange, TicketEvent
from omnigent.server.github_pr_status import BRANCH_DELETED, COMPARE_UNKNOWN, BranchHead

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

#: The payload key whose value is why the wait ended; a worker is woken on it.
WAIT_CLEARED_KEY = "wait_cleared"
_logger = logging.getLogger(__name__)
WAIT_ACTOR_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:factory-waits").hex
_SYSTEM_ACTOR_NAME = "factory-waits"
#: Pages of a project's open tickets read for waits that a finished ticket may end.
_PAGES_PER_RELEASE = 20


def _waiting_value(labels: Sequence[dict[str, Any]]) -> str | None:
    return next(
        (label.get("value", "") for label in labels if label.get("key") == WAITING_LABEL), None
    )


def open_questions(
    factory: FactoryRuntime, project: Project, *, besides: str | None, limit: int = 5
) -> list[tuple[int, str]]:
    """Up to *limit* ``(number, question)`` pairs for open tickets in *project*, other than
    *besides*, whose open ask is a question for a person (not a sign-off they owe)."""
    from omnigent.factory.project_settings import factory_settings

    settings = factory_settings(project.config)
    open_ids = [stage.id for stage in project_stages(settings).stages if not stage.is_complete]
    if not open_ids or not factory.tickets.ticket_numbers_ready():
        return []
    asked: list[tuple[int, str]] = []
    after = None
    for _ in range(_PAGES_PER_RELEASE):
        page = factory.tickets.scan_ticket_page(project.id, open_ids, after=after)
        for ticket in page.items:
            if needs_human(ticket.labels) is None or ticket.id == besides or ticket.number is None:
                continue
            ask = open_ask(
                ticket.labels,
                factory.tickets.latest_event(project.id, ticket.id, ASK_EVENT),
                requested_by=ticket.requested_by,
                owner=project.user_id,
                stage_id=ticket.stage_id,
                settings=settings,
            )
            if ask is None or ask.reason != QUESTION:
                continue
            asked.append((ticket.number, ask.question or needs_human(ticket.labels) or ""))
            if len(asked) >= limit:
                return asked
        after = page.next_cursor
        if after is None:
            break
    return asked


def wait_cleared_reason(
    factory: FactoryRuntime, project_id: str, ticket: Ticket, stages: Stages
) -> str | None:
    """Why *ticket*'s wait on another ticket is over, or ``None`` while it holds.

    Numbers that aren't ready yet can't name a deleted ticket, so nothing ends then.
    """
    raw = _waiting_value(ticket.labels)
    if raw is None or not factory.tickets.ticket_numbers_ready():
        return None
    asking = wait_question_number(raw)
    number = asking if asking is not None else wait_ticket_number(raw)
    if number is None:
        return None
    blocker = factory.tickets.get_ticket_by_number(project_id, number)
    if blocker is None:
        return f"T-{number} was deleted"
    if asking is not None and needs_human(blocker.labels) is None:
        # Its answer is on that ticket; a rule-conflict answer is also a project decision.
        return f"T-{number}'s question was answered; read the answer there"
    stage = stages.get(blocker.stage_id)
    if stage is None or not stage.is_complete:
        return None
    return f"T-{number} was cancelled" if stage.outcome == CANCELLED else f"T-{number} is done"


def clear_wait_if_ended(
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    stages: Stages,
) -> tuple[Ticket, list[TicketEvent]] | None:
    """Clear *ticket*'s wait when it has ended, with one activity line.

    Returns the ticket and the events the clearing wrote, or ``None`` when nothing was
    cleared. The line is an ordinary ticket event, so the notification path wakes the
    ticket's worker for it as it does for a priority change.
    """
    reason = wait_cleared_reason(factory, project.id, ticket, stages)
    if reason is None:
        return None
    return _clear_wait(factory, project, ticket, reason)


def _clear_wait(
    factory: FactoryRuntime, project: Project, ticket: Ticket, reason: str
) -> tuple[Ticket, list[TicketEvent]] | None:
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
    factory: FactoryRuntime,
    project: Project,
    stages: Stages,
    branch_waits: list[tuple[Ticket, BranchWait]] | None = None,
    deploy_waits: list[tuple[Ticket, DeployWait]] | None = None,
) -> list[tuple[Ticket, list[TicketEvent]]]:
    """End every wait in *project* that has ended, with the writes that ended them.

    Waits on a branch's head are appended to *branch_waits* when given, so the board scan
    finds them in this same read and ends them once it has read the branches; waits on
    the app's deploy go to *deploy_waits* the same way.
    """
    open_ids = [stage.id for stage in stages.stages if not stage.is_complete]
    if not open_ids:
        return []
    cleared: list[tuple[Ticket, list[TicketEvent]]] = []
    after = None
    for _ in range(_PAGES_PER_RELEASE):
        page = factory.tickets.scan_ticket_page(project.id, open_ids, after=after)
        for ticket in page.items:
            raw = _waiting_value(ticket.labels)
            if raw is None:
                continue
            if branch_waits is not None and (wait := wait_branch(raw)) is not None:
                branch_waits.append((ticket, wait))
                continue
            if deploy_waits is not None and (deploy := wait_deploy(raw)) is not None:
                deploy_waits.append((ticket, deploy))
                continue
            written = clear_wait_if_ended(factory, project, ticket, stages)
            if written is not None:
                cleared.append(written)
        after = page.next_cursor
        if after is None:
            break
    return cleared


#: Reads each distinct ``(owner, repo, branch)`` key's head once; see ``branch_heads``.
#: ``fresh`` skips any reused earlier read.
ReadBranchHeads = Callable[
    [Sequence[tuple[str, str, str]], bool],
    Awaitable[Mapping[tuple[str, str, str], BranchHead]],
]


#: How a branch's head relates to a wait's commit when the wait ends: past it, on a rewritten
#: line, or past a commit GitHub doesn't know. Behind or at it is a lagging read.
_PAST_THE_WAIT = frozenset({"ahead", "diverged", COMPARE_UNKNOWN})


#: Reads how each ``(owner, repo, base, head)``'s head relates to its base; see
#: ``commit_comparisons``. ``None`` is an unread pair.
ReadComparisons = Callable[
    [Sequence[tuple[str, str, str, str]]],
    Awaitable[Mapping[tuple[str, str, str, str], str | None]],
]


def branch_wait_reason(wait: BranchWait, head: BranchHead) -> str | None:
    """Why a wait on *wait*'s branch is over given its *head* read, or ``None`` while it holds.

    An unreadable branch keeps the wait, so a failed read never ends one.
    """
    if head is None or (head != BRANCH_DELETED and wait.is_head(head)):
        return None
    name = f"{wait.owner}/{wait.repo}@{wait.branch}"
    if head == BRANCH_DELETED:
        return f"{name} was deleted"
    return f"{name} moved to {head[:12]}"


async def release_branch_waits(
    factory: FactoryRuntime,
    project: Project,
    waits: Sequence[tuple[Ticket, BranchWait]],
    read_heads: ReadBranchHeads,
    compare: ReadComparisons | None = None,
) -> list[tuple[Ticket, list[TicketEvent]]]:
    """End each of *waits* whose branch's head has moved past it, reading each branch once.

    With *compare*, a lagging read of an older head keeps a wait, as does a compare that
    fails, until a later tick reads it. A head on another line ends it: the branch was
    rewritten, so no later head would descend from the wait's commit.
    """
    if not waits:
        return []
    heads = dict(await read_heads(list(dict.fromkeys(wait.key for _, wait in waits)), False))
    # A reused read may predate the wait, so a wait set on a newer head would end at once.
    # Only a fresh read ends one.
    moved = [wait.key for _, wait in waits if branch_wait_reason(wait, heads.get(wait.key))]
    if moved:
        heads.update(await read_heads(list(dict.fromkeys(moved)), True))
    relations: Mapping[tuple[str, str, str, str], str | None] = {}
    if compare is not None:
        pairs = [
            (wait.owner, wait.repo, wait.sha, head)
            for _, wait in waits
            if (head := heads.get(wait.key)) is not None
            and head != BRANCH_DELETED
            and branch_wait_reason(wait, head) is not None
        ]
        if pairs:
            relations = await compare(list(dict.fromkeys(pairs)))
    cleared: list[tuple[Ticket, list[TicketEvent]]] = []
    for ticket, wait in waits:
        head = heads.get(wait.key)
        if head is None:
            _logger.info("Kept T-%s's wait: %s couldn't be read", ticket.number, wait.key)
            continue
        reason = branch_wait_reason(wait, head)
        if reason is None:
            continue
        if compare is not None and head != BRANCH_DELETED:
            relation = relations.get((wait.owner, wait.repo, wait.sha, head))
            if relation not in _PAST_THE_WAIT:
                # Unread, or the head isn't past the wait's commit: it holds, and is read again.
                _logger.info(
                    "Kept T-%s's wait: %s is %s its commit",
                    ticket.number,
                    wait.key,
                    relation or "not compared with",
                )
                continue
        written = await asyncio.to_thread(_clear_wait, factory, project, ticket, reason)
        if written is not None:
            cleared.append(written)
    return cleared


#: How a running build relates to a deploy wait's merge when it includes the merge. A build
#: on another line ends the wait too: no deploy of this app would bring that merge.
_DEPLOYED = frozenset({"ahead", "identical"})


async def release_deploy_waits(
    factory: FactoryRuntime,
    project: Project,
    waits: Sequence[tuple[Ticket, DeployWait]],
    running: str | None,
    compare: ReadComparisons,
) -> list[tuple[Ticket, list[TicketEvent]]]:
    """End each of *waits* whose merge the *running* build includes, or can't include.

    A build that is still an older commit on the merge's line keeps the wait, as does a
    compare that fails or a build whose commit is unknown.
    """
    if not waits or running is None:
        return []
    pairs = list(dict.fromkeys((wait.owner, wait.repo, wait.sha, running) for _, wait in waits))
    relations = await compare(pairs)
    cleared: list[tuple[Ticket, list[TicketEvent]]] = []
    for ticket, wait in waits:
        relation = relations.get((wait.owner, wait.repo, wait.sha, running))
        if relation is None or relation == "behind":
            continue
        reason = (
            f"the deploy with {wait.shown} is live"
            if relation in _DEPLOYED
            else f"the app isn't built from the line {wait.shown} merged into"
        )
        written = await asyncio.to_thread(_clear_wait, factory, project, ticket, reason)
        if written is not None:
            cleared.append(written)
    return cleared
