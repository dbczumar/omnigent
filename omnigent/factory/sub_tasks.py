"""A task's sub-tasks: its ordered child tickets, with its progress and state derived.

A task is a ticket, and its child tickets (see :meth:`place_child`) are its sub-tasks,
in the parent's order. Nothing about a task is stored apart from the tickets:

- **Progress** is the sub-tasks done out of the total. A dropped sub-task (labeled
  ``dropped-by``, and in a cancelled end stage when its board has one) or one whose
  ticket is gone doesn't count.
- **State** is read from the sub-tasks' stages and asks, never written: ``done`` once
  the task is in an end stage or its last sub-task is done; ``waiting`` while a
  question is open on the task or an unfinished sub-task; ``stuck`` while an
  unfinished sub-task is flagged stuck; otherwise ``in_progress``.
- The last sub-task, "outcome confirmed", reaching Done closes the task
  (:func:`closes`); :mod:`omnigent.omni_agents.task_briefs` makes that move.

People edit sub-tasks from the task, through these functions rather than the board:
add, rename or date, drop (moved to the board's cancelled stage with a reason, never
deleted) and reorder. They need Editor on the task's project only. A write to a
sub-task on another project acts with the agent's authority, so it's limited to the
agent's own boards: the task's project and the agents it created. A sub-task on any
other board is changed by asking the agent.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from omnigent.entities import Project
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory import tickets
from omnigent.factory.access import FactoryCaller, project_access
from omnigent.factory.asks import Ask, answers, needs_human, open_ask
from omnigent.factory.assignees import ASSIGNEE_LABEL
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.runtime import FactoryRuntime
from omnigent.factory.stages import CANCELLED, DONE, Stage, Stages, project_stages
from omnigent.factory.ticket_store import (
    CHILDREN_MAX,
    TICKET_PAGE_MAX,
    TICKET_READ_MAX,
    Ticket,
    TicketFamily,
    TicketRef,
    TicketStoreError,
)
from omnigent.factory.tickets import require_level
from omnigent.omni_agents import agent_block, escalation
from omnigent.omni_agents.task_projects import linked_task, task_project_id
from omnigent.omni_agents.task_source import inherited_source_labels
from omnigent.server.auth import LEVEL_EDIT, LEVEL_READ
from omnigent.util.uuid import parse_uuid as parse_id

#: The label a ticket's optional target date (``YYYY-MM-DD``) is kept in.
TARGET_DATE_LABEL = "target-date"
#: The label a sub-task a person dropped carries, naming them, so the agent never adds
#: it back without asking.
DROPPED_BY_LABEL = "dropped-by"
#: On a sub-task cancelled because its task was, naming that task. Its chat line is the task's.
CANCELLED_WITH_LABEL = "cancelled-with"
STUCK_LABEL = "stuck"
DROP_REASON_MAX = 500
#: Longest brief, in code points; a longer one ends at a word with "…".
BRIEF_MAX_CHARS = 500
#: Furthest a clipped brief backs up to end at a word; text without spaces nearby
#: (CJK, a long URL) is cut where it is instead of losing all of it.
_WORD_BACKOFF_MAX = 40
_LAST_BREAK = re.compile(r"\s\S*$")
_TRAILING_BREAK = re.compile(r"[\s.,;:]+$")

_logger = logging.getLogger(__name__)

TaskState = Literal["in_progress", "waiting", "stuck", "done"]
SubTaskStatus = Literal["not_started", "in_progress", "waiting", "stuck", "done", "dropped"]


@dataclass(frozen=True)
class SubTask:
    """One child ticket of a task, as the task reads it.

    :param ticket: The child, or ``None`` when its ticket or project is gone.
    :param editable: Whether a person editing the task may change it here: it's on the
        task's project or one of the agents that project created.
    :param hidden: Whether the reader can't see it: it's on another agent's board they
        can't read, so only its status shows.
    :param realized: Whether it's on the project the task scaled up into, which the same
        person owns; a step moved there keeps its title.
    :param same_owner: Whether its board is owned by the person who owns the task's, such
        as a step handed to another of their agents.
    """

    ref: TicketRef
    ticket: Ticket | None
    stage: Stage | None
    first_stage: bool
    ask: Ask | None
    editable: bool
    project: Project | None = None
    hidden: bool = False
    realized: bool = False
    same_owner: bool = False

    @property
    def named(self) -> bool:
        """Whether its title may be shown: on the task's own boards, the project it realized
        or another board of the task's owner, never another person's agent's board."""
        return (self.editable or self.realized or self.same_owner) and not self.hidden

    @property
    def status(self) -> SubTaskStatus | None:
        if self.ticket is None:
            return None
        if self.stage is not None and self.stage.is_complete:
            return "dropped" if self.stage.outcome == CANCELLED else "done"
        if any(label.get("key") == DROPPED_BY_LABEL for label in self.ticket.labels):
            return "dropped"
        if self.ask is not None:
            return "waiting"
        if any(label.get("key") == STUCK_LABEL for label in self.ticket.labels):
            return "stuck"
        return "not_started" if self.first_stage else "in_progress"

    @property
    def counted(self) -> bool:
        return self.status not in (None, "dropped")


@dataclass(frozen=True)
class TaskProgress:
    """What a task's sub-tasks say about it.

    :param done: Sub-tasks done.
    :param total: Sub-tasks that count: not dropped, and still there.
    :param closes: Whether every sub-task is done while the task is still open.
    :param waiting_on: The sub-task (or the task itself, as ``None``) whose question is
        open, first in order.
    """

    done: int
    total: int
    state: TaskState
    closes: bool
    question: Ask | None
    waiting_on: SubTask | None
    stuck_on: SubTask | None
    next_up: SubTask | None

    def marker(self) -> dict[str, Any]:
        """What the brief is written from; a new brief is due only when this changes."""
        return {
            "state": self.state,
            "done": self.done,
            "total": self.total,
            "question": None
            if self.question is None
            else [
                self.waiting_on.ref.ticket_id if self.waiting_on is not None else None,
                self.question.position,
            ],
        }


def target_date(ticket: Ticket) -> str | None:
    return next(
        (
            label.get("value") or None
            for label in ticket.labels
            if label.get("key") == TARGET_DATE_LABEL
        ),
        None,
    )


def _internal(task_project: Project, project: Project) -> bool:
    """Whether *project* is one of the task's agent's own boards."""
    if project.id == task_project.id:
        return True
    block = agent_block(project.config)
    # A created agent always shares its creator's owner (see global_tasks).
    return (
        block is not None
        and block.get("created_by") == task_project.id
        and project.user_id == task_project.user_id
    )


def read_sub_tasks(
    factory: FactoryRuntime,
    task_project: Project,
    families: Mapping[str, TicketFamily],
    readable: Callable[[str], bool] | None = None,
) -> dict[str, list[SubTask]]:
    """Each task's sub-tasks, by task id, reading each project's children at once.

    The task's link authorizes reading its agent's own boards: whoever can read the task
    sees those sub-tasks. A sub-task on another agent's board is ``hidden`` unless
    *readable* says the reader can read that board; without *readable* (the server's
    own reads) nothing is hidden.
    """
    by_project: dict[str, list[str]] = {}
    for family in families.values():
        for ref in family.children:
            by_project.setdefault(ref.project_id, []).append(ref.ticket_id)
    found: dict[TicketRef, tuple[Ticket, Stages, Project, Ask | None]] = {}
    for project_id, ticket_ids in by_project.items():
        project = (
            task_project
            if project_id == task_project.id
            else factory.project(project_id, refresh_gate=False)
        )
        if project is None:
            continue
        settings = factory_settings(project.config)
        stages = project_stages(settings)
        unique = sorted(set(ticket_ids))
        children: dict[str, Ticket] = {}
        for start in range(0, len(unique), TICKET_READ_MAX):
            children.update(
                factory.tickets.get_tickets(project.id, unique[start : start + TICKET_READ_MAX])
            )
        asked = [ticket.id for ticket in children.values() if needs_human(ticket.labels)]
        asks = {}
        for start in range(0, len(asked), TICKET_PAGE_MAX):
            asks.update(
                factory.tickets.card_asks(project.id, asked[start : start + TICKET_PAGE_MAX])
            )
        for ticket in children.values():
            ask = open_ask(
                ticket.labels,
                asks.get(ticket.id),
                requested_by=ticket.requested_by,
                owner=project.user_id,
                stage_id=ticket.stage_id,
                settings=settings,
            )
            found[TicketRef(project.id, ticket.id)] = (ticket, stages, project, ask)
    task_links: dict[str, str | None] = {}

    def names_project(task_id: str, project: Project) -> bool:
        # Both ends must name each other, as elsewhere: the project's config alone
        # could be set to point at any task.
        if task_id not in task_links:
            task = factory.tickets.get_tickets(task_project.id, [task_id]).get(task_id)
            task_links[task_id] = task_project_id(task) if task is not None else None
        return task_links[task_id] == project.id

    sub_tasks: dict[str, list[SubTask]] = {}
    for task_id, family in families.items():
        rows = []
        for ref in family.children:
            entry = found.get(ref)
            if entry is None:
                rows.append(SubTask(ref, None, None, False, None, False))
                continue
            ticket, stages, project, ask = entry
            internal = _internal(task_project, project)
            realized = (
                project.id != task_project.id
                and project.user_id == task_project.user_id
                and linked_task(project) == (task_project.id, task_id)
                and names_project(task_id, project)
            )
            rows.append(
                SubTask(
                    ref,
                    ticket,
                    stages.get(ticket.stage_id),
                    ticket.stage_id == stages.initial.id,
                    ask,
                    internal,
                    project,
                    hidden=not internal and readable is not None and not readable(project.id),
                    realized=realized,
                    same_owner=task_project.user_id is not None
                    and project.user_id == task_project.user_id,
                )
            )
        sub_tasks[task_id] = rows
    return sub_tasks


def progress(
    task_stage: Stage | None, task_ask: Ask | None, sub_tasks: Sequence[SubTask]
) -> TaskProgress | None:
    """The task's progress and state, or ``None`` for a ticket without sub-tasks."""
    counted = [sub_task for sub_task in sub_tasks if sub_task.counted]
    if not counted:
        return None
    done = sum(sub_task.status == "done" for sub_task in counted)
    task_complete = task_stage is not None and task_stage.is_complete
    # The last sub-task, "outcome confirmed", is the one that finishes; one moved or
    # dropped into last place while others are open doesn't finish the task.
    all_done = done == len(counted)
    open_ones = [sub_task for sub_task in counted if sub_task.status != "done"]
    waiting_on = next((m for m in open_ones if m.status == "waiting"), None)
    stuck_on = next((m for m in open_ones if m.status == "stuck"), None)
    question = task_ask if task_ask is not None else (waiting_on.ask if waiting_on else None)
    if task_complete or all_done:
        state: TaskState = "done"
    elif question is not None:
        state = "waiting"
    elif stuck_on is not None:
        state = "stuck"
    else:
        state = "in_progress"
    return TaskProgress(
        done=done,
        total=len(counted),
        state=state,
        closes=all_done and not task_complete,
        question=question if state == "waiting" else None,
        waiting_on=waiting_on if state == "waiting" and task_ask is None else None,
        stuck_on=stuck_on if state == "stuck" else None,
        next_up=open_ones[0] if open_ones else None,
    )


def _sub_tasks(count: int) -> str:
    return f"{count} sub-task" if count == 1 else f"{count} sub-tasks"


def done_brief(done: int, total: int) -> str:
    """A done task's brief; a task closed with sub-tasks open says how many finished."""
    if done < total:
        return f"Done with {done} of {_sub_tasks(total)} finished."
    return "Done: 1 sub-task finished." if total == 1 else f"Done: all {total} sub-tasks finished."


def legacy_done_briefs(done: int, total: int) -> frozenset[str]:
    """What a close with these counts said before tasks' children were called sub-tasks."""
    noun = "milestone" if total == 1 else "milestones"
    if done < total:
        return frozenset({f"Done with {done} of {total} {noun} finished."})
    return frozenset(
        {
            "Done: 1 milestone finished."
            if total == 1
            else f"Done: all {total} milestones finished."
        }
    )


def _title(sub_task: SubTask) -> str:
    assert sub_task.ticket is not None
    # Everyone reading the task reads its brief; another agent's ticket isn't theirs
    # to name.
    if not sub_task.named:
        return "a sub-task on another board"
    return f"“{shown_title(sub_task.ticket.title)}”"


#: The "(for <agent> T-n)" an agent adds to a step it files on another board, so that
#: board's workers know whose task it is; it means nothing to the person reading it.
_FILED_FOR_SUFFIX = re.compile(r"\s*\(for [^()]+ T-\d+\)\s*$")


def shown_title(title: str) -> str:
    """*title* as a person reads it: without the suffix naming the task a step is for."""
    return _FILED_FOR_SUFFIX.sub("", title) or title


def result_brief(progress: TaskProgress, result: str) -> str:
    """The brief once a sub-task finished: what it delivered, *result*, then what's next.

    It stands in for the count, which tells the person nothing they can act on. A task
    still waiting or stuck says so after it; a done task gets its close instead.
    """
    result = result.rstrip(" .")
    if progress.state in ("waiting", "stuck"):
        return f"{result}. {brief(progress)}"
    if progress.next_up is not None:
        return f"{result}. Next: {_title(progress.next_up)}."
    return f"{result}."


def _clipped(text: str, limit: int) -> str:
    """*text*, or as much of it as fits before a closing "…", ending at a word when one is near."""
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    if not text[limit - 1].isspace() and (last_break := _LAST_BREAK.search(head)):
        if len(head) - last_break.start() <= _WORD_BACKOFF_MAX:
            head = head[: last_break.start()]
    return _TRAILING_BREAK.sub("", head) + "…"


def brief(progress: TaskProgress) -> str:
    """The task's one-line brief for *progress*."""
    count = f"{progress.done} of {_sub_tasks(progress.total)} done"
    if progress.state == "done":
        return done_brief(progress.done, progress.total)
    if progress.state == "waiting" and progress.question is not None:
        # Everyone reading the task sees its brief, so it names the question, not who.
        where = f"Question on {_title(progress.waiting_on)}" if progress.waiting_on else "Question"
        question = (progress.question.question or "waiting for an answer").strip()
        return _clipped(f"{where}: {question}", BRIEF_MAX_CHARS)
    if progress.state == "stuck" and progress.stuck_on is not None:
        return f"Stuck on {_title(progress.stuck_on)}. {count}."
    if progress.next_up is not None:
        return f"{count}. Next: {_title(progress.next_up)}."
    return f"{count}."


def done_stage(stages: Stages) -> Stage | None:
    return next((stage for stage in stages.end_stages if stage.outcome == DONE), None)


def dropped_stage(stages: Stages) -> Stage | None:
    return next((stage for stage in stages.end_stages if stage.outcome == CANCELLED), None)


# ── Reading a task ───────────────────────────────────────────────────────────


def _task(factory: FactoryRuntime, caller: FactoryCaller, task_id: str) -> Ticket:
    ticket = factory.tickets.get_ticket(caller.project.id, task_id)
    if ticket is None:
        raise OmnigentError("Ticket not found", code=ErrorCode.NOT_FOUND)
    return ticket


def task_ask(factory: FactoryRuntime, project: Project, ticket: Ticket) -> Ask | None:
    """The task's own open ask, read now, or ``None`` without one."""
    if needs_human(ticket.labels) is None:
        return None
    return open_ask(
        ticket.labels,
        factory.tickets.card_asks(project.id, [ticket.id]).get(ticket.id),
        requested_by=ticket.requested_by,
        owner=project.user_id,
        stage_id=ticket.stage_id,
        settings=factory_settings(project.config),
    )


def sub_task_needs(sub_task: SubTask, user_id: str | None, levels: Mapping[str, int]) -> bool:
    """Whether the sub-task's open question is the viewer's to answer, by *levels*: the
    viewer's own level on each project they can read. Answering writes to the
    sub-task's board, so a board they can't reach routes nothing to them."""
    if sub_task.ask is None or sub_task.project is None or sub_task.status != "waiting":
        return False
    level = levels.get(sub_task.project.id)
    if level is None:
        return False
    return answers(FactoryCaller(user_id, sub_task.project, level), sub_task.ask)


def _sub_task_view(
    sub_task: SubTask, user_id: str | None, levels: Mapping[str, int]
) -> dict[str, Any]:
    ticket = sub_task.ticket if not sub_task.hidden else None
    ask = sub_task.ask if not sub_task.hidden else None
    return {
        **sub_task.ref.view(),
        "number": ticket.number if ticket else None,
        "title": ticket.title if ticket else None,
        "status": sub_task.status,
        "target_date": target_date(ticket) if ticket else None,
        "question": ask.question if ask is not None else None,
        "needs_you": sub_task_needs(sub_task, user_id, levels),
        "dropped_by": next(
            (
                label.get("value") or None
                for label in (ticket.labels if ticket else [])
                if label.get("key") == DROPPED_BY_LABEL
            ),
            None,
        ),
        "editable": sub_task.editable,
        "hidden": sub_task.hidden,
        "updated_at": ticket.updated_at if ticket else None,
    }


def progress_view(progress: TaskProgress | None) -> dict[str, Any] | None:
    if progress is None:
        return None
    return {"done": progress.done, "total": progress.total, "state": progress.state}


def task_progress(
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    readable: Callable[[str], bool] | None = None,
) -> tuple[TaskProgress | None, list[SubTask]]:
    """One task's progress and sub-tasks, read now."""
    family = factory.tickets.get_family(project.id, ticket.id)
    children = family.children if family is not None else []
    if not children:
        return None, []
    sub_tasks = read_sub_tasks(
        factory, project, {ticket.id: TicketFamily(None, children)}, readable
    )[ticket.id]
    stages = project_stages(factory_settings(project.config))
    derived = progress(stages.get(ticket.stage_id), task_ask(factory, project, ticket), sub_tasks)
    return derived, sub_tasks


def readable_level(factory: FactoryRuntime, caller: FactoryCaller, project_id: str) -> int | None:
    """The caller's level on another board a task links to, or ``None`` when they can't read it.

    This is the predicate the task panel reads a linked board with: the board's own gates and
    the caller's reach there, through its authority principal.
    """
    try:
        there = tickets.caller_on(factory, caller, project_id)
        require_level(there, LEVEL_READ)
    except OmnigentError:
        return None
    return there.level


def task_sub_tasks(factory: FactoryRuntime, caller: FactoryCaller, task_id: str) -> dict[str, Any]:
    """A task's sub-tasks in order, with its progress and derived state."""
    require_level(caller, LEVEL_READ)
    ticket = _task(factory, caller, task_id)
    levels: dict[str, int | None] = {caller.project.id: caller.level}

    def level_on(project_id: str) -> int | None:
        if project_id not in levels:
            levels[project_id] = readable_level(factory, caller, project_id)
        return levels[project_id]

    derived, sub_tasks = task_progress(
        factory, caller.project, ticket, lambda project_id: level_on(project_id) is not None
    )
    if not any(sub_task.ticket is not None and not sub_task.hidden for sub_task in sub_tasks):
        # As on the Tasks list: with no sub-task the viewer can see, the hand-off's is shown.
        sub_tasks = [
            *sub_tasks,
            *_receiver_sub_task(
                factory,
                caller.project,
                ticket,
                lambda project_id: level_on(project_id) is not None,
            ),
        ]
    for sub_task in sub_tasks:
        if sub_task.project is not None:
            level_on(sub_task.project.id)
    readable = {key: value for key, value in levels.items() if value is not None}
    return {
        "object": "task.sub_tasks",
        "task_id": ticket.id,
        "progress": progress_view(derived),
        "data": [_sub_task_view(sub_task, caller.user_id, readable) for sub_task in sub_tasks],
        "hand_off_ask": _hand_off_ask(factory, caller, ticket, level_on),
    }


def _receiver_sub_task(
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    readable: Callable[[str], bool],
) -> list[SubTask]:
    """The ticket the task's hand-off links to as its one sub-task, as the Tasks list shows
    it on a task with none of its own. It isn't the task's child, so it can't be changed here."""
    stage = project_stages(factory_settings(project.config)).get(ticket.stage_id)
    if stage is not None and stage.is_complete:
        return []
    # Imported here: the hand-off link reads this module's asks.
    from omnigent.omni_agents.hand_off_link import linked_receiver

    try:
        receiver = linked_receiver(factory, ticket)
        if receiver is None or not readable(receiver.project_id):
            # Unlike a child, it isn't the task's to show: only the viewer's own reach shows it.
            return []
        family = TicketFamily(None, [TicketRef(receiver.project_id, receiver.id)])
        read = read_sub_tasks(factory, project, {ticket.id: family}, readable)[ticket.id]
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        # The panel's own sub-tasks and hand-off question still read without it.
        _logger.warning("Could not read a hand-off's receiving ticket (%s)", type(exc).__name__)
        return []
    return [replace(sub_task, editable=False) for sub_task in read]


def _hand_off_ask(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket: Ticket,
    level_on: Callable[[str], int | None],
) -> dict[str, Any] | None:
    """The question asked down the task's hand-off that the viewer answers, as the Tasks list
    reads it, so the task's panel can raise it as it does a sub-task's."""
    stage = project_stages(factory_settings(caller.project.config)).get(ticket.stage_id)
    if stage is not None and stage.is_complete:
        return None
    # Imported here: the hand-off link reads this module's asks.
    from omnigent.omni_agents.hand_off_link import hand_off_question

    waiting = hand_off_question(factory, ticket, caller.user_id, level_on)
    if waiting is None:
        return None
    return {
        key: waiting[key] for key in ("project_id", "ticket_id", "number", "title", "project_name")
    }


# ── Editing sub-tasks ───────────────────────────────────────────────────────


def _person(caller: FactoryCaller) -> None:
    require_level(caller, LEVEL_EDIT)
    if caller.source_session_id is not None:
        # Agents edit their tasks' children with the ticket tools and their own access.
        raise OmnigentError(
            "Agents change sub-tasks with the ticket tools", code=ErrorCode.FORBIDDEN
        )


def _valid_date(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return ""
    try:
        dt.date.fromisoformat(value)
    except ValueError as exc:
        raise OmnigentError(
            "target_date must be a day like 2027-01-31", code=ErrorCode.INVALID_INPUT
        ) from exc
    if len(value) != 10:
        raise OmnigentError(
            "target_date must be a day like 2027-01-31", code=ErrorCode.INVALID_INPUT
        )
    return value


def _who(caller: FactoryCaller) -> str:
    return caller.user_id or "someone"


def _sub_task(
    factory: FactoryRuntime, caller: FactoryCaller, task: Ticket, child: TicketRef
) -> tuple[SubTask, Project, FactoryCaller]:
    """*child* as one of *task*'s sub-tasks the caller may change, with a caller acting
    with the agent's authority on its project."""
    family = factory.tickets.get_family(caller.project.id, task.id)
    if family is None or child not in family.children:
        raise OmnigentError(
            "That ticket isn't one of this task's sub-tasks", code=ErrorCode.INVALID_INPUT
        )
    sub_task = read_sub_tasks(factory, caller.project, {task.id: TicketFamily(None, [child])})[
        task.id
    ][0]
    if sub_task.ticket is None:
        raise OmnigentError("That sub-task's ticket is gone", code=ErrorCode.NOT_FOUND)
    if not sub_task.editable:
        raise OmnigentError(
            "That sub-task is on another agent's board; ask this agent to change it",
            code=ErrorCode.FORBIDDEN,
        )
    project = (
        caller.project
        if child.project_id == caller.project.id
        else factory.project(child.project_id, refresh_gate=False)
    )
    if project is None:
        raise OmnigentError("That sub-task's ticket is gone", code=ErrorCode.NOT_FOUND)
    # The task's link and the person's Editor access on the task authorize this write on
    # the agent's own board, which the person may have no access to.
    acting = replace(caller, project=project, level=LEVEL_EDIT)
    return sub_task, project, acting


def _ref(project_id: str | None, ticket_id: str, home: str) -> TicketRef:
    project = parse_id(project_id) if project_id is not None else home
    ticket = parse_id(ticket_id)
    if project is None or ticket is None:
        raise OmnigentError("Ticket not found", code=ErrorCode.NOT_FOUND)
    return TicketRef(project, ticket)


def _note(
    factory: FactoryRuntime, caller: FactoryCaller, task: Ticket, change: dict[str, Any]
) -> None:
    """One timeline line on the task for a sub-task change made on its child."""
    event = factory.tickets.append_event(
        caller.project.id,
        task.id,
        kind="updated",
        payload={"changes": {"sub_task": change}},
        actor=caller.actor,
    )
    if event is not None:
        factory.ticket_events_written(event, [event])


def add_sub_task(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    task_id: str,
    *,
    title: str,
    position: int | None = None,
    target_date: str | None = None,
) -> dict[str, Any]:
    """File a sub-task on the task's project and place it among the task's sub-tasks.

    It's related to the task too, so a person's chat with the agent reads it as theirs;
    the agent's team decides who does it.
    """
    from omnigent.omni_agents.task_projects import refuse_agent_board_sub_task

    _person(caller)
    task = _task(factory, caller, task_id)
    refuse_agent_board_sub_task(factory, caller.project, task.id)
    date = _valid_date(target_date)
    family = factory.tickets.get_family(caller.project.id, task.id)
    if family is not None and len(family.children) >= CHILDREN_MAX:
        # Checked before filing, so a full task doesn't leave a ticket behind.
        raise OmnigentError(
            f"A task can have at most {CHILDREN_MAX} sub-tasks", code=ErrorCode.INVALID_INPUT
        )
    reference = f"T-{task.number}" if task.number else "its task"
    created = tickets.create_ticket(
        factory,
        caller,
        title=title,
        description=f"A sub-task of {reference}, “{task.title}”, added from the task.",
        labels=[
            *([{"key": TARGET_DATE_LABEL, "value": date}] if date else ()),
            *inherited_source_labels(task.labels),
        ],
        related_ids=[task.id],
    )
    tickets.place_child(factory, caller, task.id, created["id"], position=position)
    return task_sub_tasks(factory, caller, task.id)


def edit_sub_task(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    task_id: str,
    child_ticket_id: str,
    *,
    child_project_id: str | None = None,
    title: str | None = None,
    target_date: str | None = None,
) -> dict[str, Any]:
    """Rename a sub-task or set or clear (``""``) its target date.

    A sub-task already being worked on, without an open question, also gets a comment
    saying what changed, which reaches its assignee.
    """
    _person(caller)
    task = _task(factory, caller, task_id)
    child = _ref(child_project_id, child_ticket_id, caller.project.id)
    sub_task, _project, acting = _sub_task(factory, caller, task, child)
    assert sub_task.ticket is not None
    date = _valid_date(target_date)
    title = title.strip() if title is not None else None
    renamed = title if title and title != sub_task.ticket.title else None
    dated = date if date is not None and date != (target_date_of(sub_task) or "") else None
    if renamed is None and dated is None:
        return task_sub_tasks(factory, caller, task.id)
    said = []
    if renamed is not None:
        said.append(f"renamed this sub-task to “{renamed}”")
    if dated is not None:
        said.append(f"set its target date to {dated}" if dated else "cleared its target date")
    # A person's comment on a sub-task with an open question would count as their
    # answer, so a waiting one hears of the change from the task's timeline instead.
    working = sub_task.status in ("in_progress", "stuck")
    tickets.update_ticket(
        factory,
        acting,
        child.ticket_id,
        title=renamed,
        add_labels=[{"key": TARGET_DATE_LABEL, "value": dated}] if dated else (),
        remove_labels=[TARGET_DATE_LABEL] if dated == "" else (),
        comment=(f"{_who(caller)} {' and '.join(said)} from the task." if working else None),
    )
    change: dict[str, Any] = {"action": "renamed" if renamed else "dated", **child.view()}
    if renamed is not None:
        change["title"] = renamed
    if dated is not None:
        change["target_date"] = dated or None
    _note(factory, caller, task, change)
    return task_sub_tasks(factory, caller, task.id)


def target_date_of(sub_task: SubTask) -> str | None:
    return target_date(sub_task.ticket) if sub_task.ticket is not None else None


def drop_sub_task(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    task_id: str,
    child_ticket_id: str,
    *,
    child_project_id: str | None = None,
    reason: str,
) -> dict[str, Any]:
    """Drop a sub-task with *reason*, never deleting it: move it to its board's cancelled
    stage, and mark who dropped it so the agent doesn't add it back unasked."""
    _person(caller)
    reason = reason.strip()
    if not reason:
        raise OmnigentError("Say why the sub-task is dropped", code=ErrorCode.INVALID_INPUT)
    task = _task(factory, caller, task_id)
    child = _ref(child_project_id, child_ticket_id, caller.project.id)
    sub_task, project, acting = _sub_task(factory, caller, task, child)
    if sub_task.status in ("done", "dropped"):
        raise OmnigentError("That sub-task is already finished", code=ErrorCode.INVALID_INPUT)
    dropped = dropped_stage(project_stages(factory_settings(project.config)))
    # A board without a cancelled stage keeps the ticket where it is; its label is what
    # marks it dropped. An ordinary board unassigns it so no worker carries on. An
    # agent's board always keeps an agent assignee, which the comment tells to stop.
    unassign = dropped is None and not escalation.applies(project)
    tickets.update_ticket(
        factory,
        acting,
        child.ticket_id,
        stage_id=dropped.id if dropped is not None else None,
        add_labels=[{"key": DROPPED_BY_LABEL, "value": _who(caller)}],
        remove_labels=[ASSIGNEE_LABEL] if unassign else (),
        comment=f"{_who(caller)} dropped this sub-task from the task: {reason}",
    )
    _note(factory, caller, task, {"action": "dropped", **child.view(), "reason": reason})
    return task_sub_tasks(factory, caller, task.id)


def cancel_open_sub_tasks(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    task: Ticket,
    *,
    keep_on: Collection[str] = (),
) -> None:
    """Cancel the unfinished sub-tasks of *task*, just cancelled by *caller*, with it.

    Done sub-tasks stay done. Each cancelled one ends its worker as any end stage does,
    and is labeled with the task so its chat hears of it only through the task's line
    and reopening the task brings it back. One timeline line on the task names them.
    Only boards of the task's owner are written, another agent's only with the caller's
    own Editor access there, and none in *keep_on*; a failure on one sub-task is logged
    and leaves the rest to go on.
    """
    from omnigent.factory.tickets import LABELS_MAX

    family = factory.tickets.get_family(caller.project.id, task.id)
    if family is None or not family.children:
        return
    cancelled: list[str] = []
    for sub_task in read_sub_tasks(factory, caller.project, {task.id: family})[task.id]:
        child = sub_task.ticket
        if (
            child is None
            or sub_task.project is None
            or not _cascades(sub_task)
            or sub_task.project.id in keep_on
            or sub_task.status in ("done", "dropped")
        ):
            continue
        stages = project_stages(factory_settings(sub_task.project.config))
        stage = dropped_stage(stages)
        # Read again: a worker may have finished it since the sub-tasks were read.
        current = factory.tickets.get_ticket(sub_task.project.id, child.id)
        if stage is None or current is None or _is_complete(stages, current):
            continue
        # A sub-task with no room for the label is still cancelled, and keeps its own line.
        room = sum(1 for label in current.labels if label.get("key") != CANCELLED_WITH_LABEL)
        labels = [{"key": CANCELLED_WITH_LABEL, "value": task.id}] if room < LABELS_MAX else []
        acting = _cascade_caller(factory, caller, sub_task)
        if acting is None:
            continue
        try:
            tickets.update_ticket(factory, acting, child.id, stage_id=stage.id, add_labels=labels)
        except Exception:
            _logger.warning("Couldn't cancel sub-task %s with its task", child.id, exc_info=True)
            continue
        if child.number is not None:
            cancelled.append(f"T-{child.number}")
    if cancelled:
        _note(factory, caller, task, {"action": "cancelled", "references": cancelled})


def restore_cancelled_sub_tasks(
    factory: FactoryRuntime, caller: FactoryCaller, task: Ticket
) -> None:
    """Bring back the sub-tasks cancelled with *task*, which *caller* just reopened.

    Each goes back to its board's first stage without the label, so the reopened task
    doesn't read as finished and a later cancel of it alone is told as usual.
    """
    family = factory.tickets.get_family(caller.project.id, task.id)
    if family is None or not family.children:
        return
    for sub_task in read_sub_tasks(factory, caller.project, {task.id: family})[task.id]:
        child = sub_task.ticket
        if child is None or sub_task.project is None or not _cascades(sub_task):
            continue
        if not any(
            label.get("key") == CANCELLED_WITH_LABEL and label.get("value") == task.id
            for label in child.labels
        ):
            continue
        stages = project_stages(factory_settings(sub_task.project.config))
        acting = _cascade_caller(factory, caller, sub_task)
        if acting is None:
            continue
        try:
            tickets.update_ticket(
                factory,
                acting,
                child.id,
                stage_id=stages.initial.id if sub_task.status == "dropped" else None,
                remove_labels=[CANCELLED_WITH_LABEL],
            )
        except Exception:
            _logger.warning("Couldn't reopen sub-task %s with its task", child.id, exc_info=True)


def cancel_hand_offs_of_boards(
    factory: FactoryRuntime, user_id: str | None, board_ids: Collection[str]
) -> None:
    """Cancel what the open tasks on *board_ids*, agents *user_id* is deleting, handed to
    other boards, so no hand-off outlives the agent that asked for it. Each is labeled
    with its task, as a task's own cancel labels it, so a restore brings it back."""
    for caller, task in _open_tasks_of_boards(factory, user_id, board_ids):
        try:
            cancel_open_sub_tasks(factory, caller, task, keep_on=board_ids)
        except Exception:
            _logger.warning("Couldn't cancel the hand-offs of %s", task.id, exc_info=True)


def restore_hand_offs_of_boards(
    factory: FactoryRuntime, user_id: str | None, board_ids: Collection[str]
) -> None:
    """Bring back what :func:`cancel_hand_offs_of_boards` cancelled, for the agents
    *user_id* just restored; a task closed meanwhile keeps its sub-tasks closed."""
    for caller, task in _open_tasks_of_boards(factory, user_id, board_ids):
        try:
            restore_cancelled_sub_tasks(factory, caller, task)
        except Exception:
            _logger.warning("Couldn't reopen the hand-offs of %s", task.id, exc_info=True)


def _open_tasks_of_boards(
    factory: FactoryRuntime, user_id: str | None, board_ids: Collection[str]
) -> list[tuple[FactoryCaller, Ticket]]:
    """Every open task on *board_ids* with a sub-task on another board, each with
    *user_id*'s Editor access to its board; a board they can't edit is left out. Read
    in full before any is changed, as a change moves a task up the board's order."""
    found: list[tuple[FactoryCaller, Ticket]] = []
    for board_id in board_ids:
        try:
            caller = project_access(factory, board_id, user_id, min_level=LEVEL_EDIT)
        except OmnigentError:
            continue
        stages = project_stages(factory_settings(caller.project.config))
        open_ids = [stage.id for stage in stages.stages if not stage.is_complete]
        after: str | None = None
        while True:
            page = factory.tickets.list_tickets(
                board_id, stage_ids=open_ids, after=after, limit=TICKET_PAGE_MAX
            )
            for ticket in page.items:
                family = factory.tickets.get_family(board_id, ticket.id)
                if family is not None and any(
                    ref.project_id not in board_ids for ref in family.children
                ):
                    found.append((caller, ticket))
            if page.next_cursor is None:
                break
            after = page.next_cursor
    return found


def _cascades(sub_task: SubTask) -> bool:
    """Whether the task's cancel and reopen carry to *sub_task*: it's on one of the agent's
    own boards, or handed to another agent of the same owner, which nobody else would
    close."""
    return sub_task.editable or sub_task.same_owner


def _cascade_caller(
    factory: FactoryRuntime, caller: FactoryCaller, sub_task: SubTask
) -> FactoryCaller | None:
    """Who edits *sub_task* for a task *caller* moved, or ``None`` to skip it.

    A person edits the agent's own boards as they edit its sub-tasks; another agent's
    board, and any board for an agent session, only with the caller's own Editor access
    there.
    """
    project = sub_task.project
    assert project is not None
    if caller.source_session_id is None and sub_task.editable:
        return replace(caller, project=project, level=LEVEL_EDIT)
    try:
        acting = tickets.caller_on(factory, caller, project.id, writing=True)
        require_level(acting, LEVEL_EDIT)
    except OmnigentError:
        return None
    return acting


def _is_complete(stages: Stages, ticket: Ticket) -> bool:
    stage = stages.get(ticket.stage_id) if ticket.stage_id else None
    return stage is not None and stage.is_complete


def move_sub_task(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    task_id: str,
    child_ticket_id: str,
    *,
    child_project_id: str | None = None,
    position: int,
) -> dict[str, Any]:
    """Move a sub-task to *position* in the task's order. The order is the task's own,
    so this needs no access to the sub-task's board."""
    _person(caller)
    task = _task(factory, caller, task_id)
    child = _ref(child_project_id, child_ticket_id, caller.project.id)
    family = factory.tickets.get_family(caller.project.id, task.id)
    if family is None or child not in family.children:
        raise OmnigentError(
            "That ticket isn't one of this task's sub-tasks", code=ErrorCode.INVALID_INPUT
        )
    try:
        written = factory.tickets.place_child(
            TicketRef(caller.project.id, task.id), child, position=position, actor=caller.actor
        )
    except TicketStoreError as exc:
        raise OmnigentError(str(exc), code=ErrorCode.INVALID_INPUT) from exc
    if written is not None:
        tickets._announce_family_write(factory, written)
    return task_sub_tasks(factory, caller, task.id)


def sub_task_progress(
    factory: FactoryRuntime,
    project: Project,
    tasks: Iterable[Ticket],
    families: Mapping[str, TicketFamily],
    asks: Mapping[str, Ask | None],
) -> tuple[dict[str, TaskProgress | None], dict[str, list[SubTask]]]:
    """Each task's progress, for a list of a project's tasks read together."""
    with_children = {
        ticket_id: family for ticket_id, family in families.items() if family.children
    }
    sub_tasks = read_sub_tasks(factory, project, with_children) if with_children else {}
    stages = project_stages(factory_settings(project.config))
    return (
        {
            ticket.id: progress(
                stages.get(ticket.stage_id), asks.get(ticket.id), sub_tasks.get(ticket.id, [])
            )
            for ticket in tasks
        },
        sub_tasks,
    )
