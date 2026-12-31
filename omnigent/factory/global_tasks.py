"""The global Tasks list: Factory tickets across every project a person can see.

A task is a ticket. Its state is read from the board it's on: Done in an end stage
(cancelled ones are labeled so), In progress in any active stage, though one still in
the board's first stage with no session on it and no sub-tasks hasn't started. An open ask the
caller can answer puts it in "Needs you", as does a permission prompt in a session
working it (:mod:`omnigent.factory.task_approvals`), and an open task on an agent at its monthly
limit is paused for the budget. An agent's unstarted tasks whose router has no session are
stalled, asked about as recovery questions (:mod:`omnigent.factory.recovery_asks`). A task's
child tickets are its sub-tasks (:mod:`omnigent.factory.sub_tasks`): they show in it rather
than as tasks, its progress counts them, and a question on one the caller answers is the
task's.
Nothing new is stored.
"""

from __future__ import annotations

import copy
import logging
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Query, Request, Response

from omnigent.db.statement_count import StatementCount, counting_statements
from omnigent.db.utils import now_epoch
from omnigent.entities import Conversation, Project
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.access import FactoryAccess, FactoryCaller, available_factory
from omnigent.factory.asks import answers, needs_human, open_ask
from omnigent.factory.assignees import (
    ASSIGNEE_LABEL,
    REMOVED_ROLE,
    Roles,
    assigned_identity,
    names_a_role,
    project_roles_many,
    shown_labels,
)
from omnigent.factory.list_executor import LIST_READS
from omnigent.factory.priority import priority_name
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.recovery_asks import not_started_asks
from omnigent.factory.runtime import FactoryRuntime
from omnigent.factory.stages import CANCELLED, Stages, project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.sub_tasks import (
    STUCK_LABEL,
    TARGET_DATE_LABEL,
    SubTask,
    TaskProgress,
    progress_view,
    sub_task_needs,
    sub_task_progress,
)
from omnigent.factory.task_spin import (
    assigned_to_agent,
    quiet_too_long,
    spins,
    started_now,
)
from omnigent.factory.ticket_card_status import TicketWorkers, boards_ticket_workers
from omnigent.factory.ticket_store import (
    TICKET_PAGE_MAX,
    TICKET_READ_MAX,
    Ticket,
    TicketFamily,
    TicketRef,
)
from omnigent.omni_agents import agent_block, agent_name
from omnigent.omni_agents.categories import CATEGORY_LABEL, CATEGORY_MAX_CHARS, category_key
from omnigent.omni_agents.task_source import task_source
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.server.routes._auth_helpers import require_user
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY, ItemPageRequest
from omnigent.util.uuid import parse_uuid as parse_id

_logger = logging.getLogger(__name__)

#: Most tickets the list reads, newest update first, in one statement.
TASKS_READ_MAX = 500
#: The built-in agent every person has, whose Tasks list gathers what waits on them.
OMNI_BUILTIN = "omni"
DAY_SECONDS = 24 * 3600


class _RepeatedReads:
    """A store that answers each repeated read of *reads* from its first answer.

    One list's rows mostly share a few boards, chats and agent threads, and each row reads
    them again; over a remote database those repeats are most of the list's time.
    """

    def __init__(self, store: Any, reads: frozenset[str]) -> None:
        self._store = store
        self._reads = reads
        self._answers: dict[tuple[Any, ...], Any] = {}

    def has(
        self, name: str, args: tuple[Any, ...], kwargs: tuple[tuple[str, Any], ...] = ()
    ) -> bool:
        return (name, args, kwargs) in self._answers

    def seed(
        self,
        name: str,
        args: tuple[Any, ...],
        answer: Any,
        kwargs: tuple[tuple[str, Any], ...] = (),
    ) -> None:
        """Answer the read ``name(*args, **kwargs)`` with what the list has already read."""
        self._answers[(name, args, kwargs)] = answer

    def __getattr__(self, name: str) -> Any:
        read = getattr(self._store, name)
        if name not in self._reads:
            return read

        def memoized(*args: Any, **kwargs: Any) -> Any:
            key = (name, args, tuple(sorted(kwargs.items())))
            if key not in self._answers:
                # A read that raises isn't kept, so the caller's fallback runs each time.
                self._answers[key] = read(*args, **kwargs)
            return self._answers[key]

        return memoized


class _ListedTickets(_RepeatedReads):
    """Ticket reads, a batch read answering the tickets the list has already read, and those
    a prefetch read for several boards. Each card's ask and session links are kept by card,
    so a batch read for many boards answers each board's own read of them."""

    def __init__(
        self,
        store: Any,
        reads: frozenset[str],
        prefetched: Mapping[Any, Ticket],
        links: Mapping[tuple[str, str], list[str]] | None = None,
    ) -> None:
        super().__init__(store, reads)
        self._prefetched = prefetched
        #: Each card's latest ask, ``None`` for one read without one.
        self._asks: dict[tuple[str, str], Any] = {}
        #: Each card's newest session links.
        self._links: dict[tuple[str, str], list[str]] = dict(links or {})

    def _known(self, project_id: str, ticket_id: str) -> tuple[bool, Ticket | None]:
        """Whether the ticket is read already, and what was read (``None`` for none found)."""
        key = ("get_ticket", (project_id, ticket_id), ())
        if key in self._answers:
            return True, self._answers[key]
        ticket = self._prefetched.get((project_id, ticket_id))
        return ticket is not None, ticket

    def get_ticket(self, project_id: str, ticket_id: str, **kwargs: Any) -> Ticket | None:
        if kwargs:
            return cast(Ticket | None, self._store.get_ticket(project_id, ticket_id, **kwargs))
        known, ticket = self._known(project_id, ticket_id)
        if not known:
            ticket = self._store.get_ticket(project_id, ticket_id)
            self._answers[("get_ticket", (project_id, ticket_id), ())] = ticket
        return ticket

    def get_tickets(self, project_id: str, ticket_ids: Sequence[str]) -> dict[str, Ticket]:
        # A task's sub-tasks are mostly on its own board, so listed with it already.
        found: dict[str, Ticket] = {}
        missing: list[str] = []
        for ticket_id in ticket_ids:
            known, ticket = self._known(project_id, ticket_id)
            if ticket is not None:
                found[ticket_id] = ticket
            elif not known:
                missing.append(ticket_id)
        return {**found, **(self._store.get_tickets(project_id, missing) if missing else {})}

    def read_families(self, cards: Iterable[tuple[str, str]]) -> None:
        """Read the tickets and families of *cards* not read yet, across boards, so each
        card's own ticket and family reads are answered; a card not found reads as missing."""
        wanted = sorted(
            {
                card
                for card in cards
                if not self._known(*card)[0] or not self.has("get_family", card)
            }
        )
        for start in range(0, len(wanted), TICKET_READ_MAX):
            page = wanted[start : start + TICKET_READ_MAX]
            read = self._store.get_families_across(
                sorted({project_id for project_id, _ in page}),
                sorted({ticket_id for _, ticket_id in page}),
            )
            for project_id, ticket_id in page:
                entry = read.get((parse_id(project_id) or "", parse_id(ticket_id) or ""))
                if not self._known(project_id, ticket_id)[0]:
                    self.seed(
                        "get_ticket",
                        (project_id, ticket_id),
                        entry[0] if entry is not None else None,
                    )
                if not self.has("get_family", (project_id, ticket_id)):
                    self.seed(
                        "get_family",
                        (project_id, ticket_id),
                        entry[1] if entry is not None else None,
                    )

    def card_asks(self, project_id: str, ticket_ids: Sequence[str]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        missing: list[str] = []
        for ticket_id in dict.fromkeys(ticket_ids):
            if (project_id, ticket_id) not in self._asks:
                missing.append(ticket_id)
            elif (event := self._asks[(project_id, ticket_id)]) is not None:
                found[ticket_id] = event
        if missing:
            read = self._store.card_asks(project_id, missing)
            for ticket_id in missing:
                self._asks[(project_id, ticket_id)] = read.get(parse_id(ticket_id) or "")
            found.update(read)
        return found

    def read_asks(self, cards: Iterable[tuple[str, str]]) -> None:
        """Read the latest ask of each of *cards* not read yet, across boards."""
        wanted = list(dict.fromkeys(card for card in cards if card not in self._asks))
        for start in range(0, len(wanted), TICKET_PAGE_MAX):
            page = wanted[start : start + TICKET_PAGE_MAX]
            read = self._store.card_asks_across(page)
            for card in page:
                self._asks[card] = read.get((parse_id(card[0]) or "", parse_id(card[1]) or ""))

    def card_session_ids_across(
        self, cards: Sequence[tuple[str, str]]
    ) -> dict[tuple[str, str], list[str]]:
        missing = [card for card in dict.fromkeys(cards) if card not in self._links]
        if missing:
            self._links.update(self._store.card_session_ids_across(missing))
        return {card: list(self._links[card]) for card in cards if card in self._links}


class _ListedConversations(_RepeatedReads):
    """Conversation reads, each repeated one answered once, and several sessions read at once."""

    def read_conversations(self, conversation_ids: Iterable[str]) -> None:
        """Read the sessions of *conversation_ids* not read yet in one read, which their own
        reads then answer; a session not found reads as missing."""
        wanted = sorted(
            {
                conversation_id
                for conversation_id in conversation_ids
                if not self.has("get_conversation", (conversation_id,))
                # A malformed id is left to its own read, which reports it as before.
                and parse_id(conversation_id) is not None
            }
        )
        if not wanted:
            return
        found = self._store.get_conversations(wanted)
        for conversation_id in wanted:
            # Found under its stored spelling, which a label's spelling may differ from.
            self.seed("get_conversation", (conversation_id,), found.get(parse_id(conversation_id)))

    def read_item_pages(self, calls: Iterable[tuple[str, Mapping[str, Any]]]) -> None:
        """Read the ``list_items`` pages of *calls*, each a session and its read's arguments,
        not read yet together, which their own reads then answer; a page the batch leaves out
        is read on its own as before."""
        wanted = list(
            dict.fromkeys(
                (conversation_id, key)
                for conversation_id, kwargs in calls
                if not self.has(
                    "list_items", (conversation_id,), key := tuple(sorted(kwargs.items()))
                )
            )
        )
        if not wanted:
            return
        pages = self._store.list_item_pages(
            [ItemPageRequest(conversation_id, **dict(key)) for conversation_id, key in wanted]
        )
        for index, page in pages.items():
            conversation_id, key = wanted[index]
            self.seed("list_items", (conversation_id,), page, key)

    def has_items(self, conversation_id: str, kwargs: Mapping[str, Any]) -> bool:
        """Whether the ``list_items`` read of *conversation_id* with *kwargs* is answered."""
        return self.has("list_items", (conversation_id,), tuple(sorted(kwargs.items())))


_CONVERSATION_READS = frozenset(
    {"list_items", "get_item", "get_conversation", "factory_delivery_echo"}
)
_TICKET_READS = frozenset({"get_ticket", "get_family"})


class _ListReads:
    """*factory* for one list's reads, each repeated read answered once."""

    def __init__(self, factory: FactoryRuntime, prefetch: BoardsPrefetch | None = None) -> None:
        self._factory = factory
        self.prefetch = prefetch
        self._projects = _RepeatedReads(factory, frozenset({"project"}))
        for project_id, project in (prefetch.projects if prefetch is not None else {}).items():
            self._projects.seed("project", (project_id,), project, (("refresh_gate", False),))
        self.tickets = _ListedTickets(
            factory.tickets,
            _TICKET_READS,
            prefetch.tickets if prefetch is not None else {},
            prefetch.links if prefetch is not None else None,
        )
        store = factory.conversation_store
        self.conversation_store = (
            _ListedConversations(store, _CONVERSATION_READS) if store is not None else None
        )
        #: Whether each board is active, and each session as a board's delivery check reads it,
        #: so several boards' lists read each once.
        self._active: dict[str, bool] = {}
        self._delivery_sessions: dict[tuple[tuple[str, ...], str], Conversation | None] = {}

    def projects_active(self, projects: Sequence[Project]) -> set[str]:
        missing = list(
            {
                project.id: project for project in projects if project.id not in self._active
            }.values()
        )
        if missing:
            active = self._factory.projects_active(missing)
            self._active.update((project.id, project.id in active) for project in missing)
        return {project.id for project in projects if self._active[project.id]}

    def read_project_sessions(
        self, session_ids: Sequence[str], *, label_keys: tuple[str, ...]
    ) -> dict[str, Conversation | None]:
        keys = tuple(sorted(set(label_keys)))
        missing = [
            sid for sid in dict.fromkeys(session_ids) if (keys, sid) not in self._delivery_sessions
        ]
        if missing:
            found = self._factory.read_project_sessions(missing, label_keys=keys)
            self._delivery_sessions.update(((keys, sid), found[sid]) for sid in missing)
        return {sid: self._delivery_sessions[(keys, sid)] for sid in session_ids}

    def project(self, project_id: str, *, refresh_gate: bool = True) -> Project | None:
        return self._projects.project(project_id, refresh_gate=refresh_gate)

    def read_sub_task_boards(self, families: Mapping[tuple[str, str], TicketFamily]) -> None:
        """Read the boards of the families' sub-tasks in one read, which their own project reads
        then answer, rather than one read a board. A board not found reads as before."""
        self.read_boards(ref.project_id for family in families.values() for ref in family.children)

    def read_boards(self, board_ids: Iterable[str]) -> None:
        """Read *board_ids* not read yet in one read, which their own project reads then
        answer. A board not found reads as before."""
        kwargs = (("refresh_gate", False),)
        missing = sorted(
            {board for board in board_ids if not self._projects.has("project", (board,), kwargs)}
        )
        if not missing:
            return
        try:
            found = self._factory.projects(missing)
        except Exception:  # noqa: BLE001 -- each board's read reports its own failure.
            return
        for board in missing:
            self._projects.seed("project", (board,), found.get(board), kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._factory, name)


def prompts_go_to(project: Project, level: int, ticket: Ticket, user_id: str | None) -> bool:
    """Whether a worker's permission prompt on *ticket* is *user_id*'s to answer.

    On an agent's board it goes to the task's requester, if they can still chat with the
    agent, and to its Managers; elsewhere only to the board's Managers.

    :param level: *user_id*'s level on *project*.
    """
    if level >= LEVEL_MANAGE:
        return True
    return (
        agent_block(project.config) is not None
        and level >= LEVEL_EDIT
        and user_id is not None
        and ticket.requested_by == user_id
    )


def _label(ticket: Ticket, key: str) -> str | None:
    return next(
        (label.get("value") or None for label in ticket.labels if label.get("key") == key), None
    )


def _shown_assignee(ticket: Ticket, roles: Roles | None) -> str | None:
    """The assignee as people read it: a role by its current name, a person as stored."""
    value = _label(ticket, ASSIGNEE_LABEL)
    identity_id = assigned_identity(value)
    if identity_id is None or roles is None:
        return value
    return roles.names.get(identity_id, REMOVED_ROLE)


def _shown_labels(ticket: Ticket, roles: Roles | None) -> list[dict[str, Any]]:
    """The labels as the ticket view shows them; without roles, no assignee to misname."""
    if roles is not None:
        return shown_labels(ticket.labels, roles)
    return [dict(label) for label in ticket.labels if label.get("key") != ASSIGNEE_LABEL]


def _stage_view(stages: Stages, stage_id: str) -> dict[str, Any]:
    stage = stages.get(stage_id)
    if stage is None:
        return {"id": stage_id, "name": stage_id, "is_complete": False, "outcome": None}
    return {
        "id": stage.id,
        "name": stage.name,
        "is_complete": stage.is_complete,
        "outcome": stage.outcome,
    }


def _task_row(
    ticket: Ticket,
    project: Project,
    level: int,
    stages: Stages,
    settings: dict[str, Any],
    ask_event: Any,
    user_id: str | None,
    now: int,
    roles: Roles | None,
    staffed: bool,
) -> dict[str, Any]:
    stage = _stage_view(stages, ticket.stage_id)
    done = bool(stage["is_complete"])
    # A finished task asks nothing: a flag raised before it finished, such as a role that
    # was down, can outlive the work it was about.
    ask = (
        None
        if done
        else open_ask(
            ticket.labels,
            ask_event,
            requested_by=ticket.requested_by,
            owner=project.user_id,
            stage_id=ticket.stage_id,
            settings=settings,
        )
    )
    caller = FactoryCaller(user_id, project, level)
    needs_you = ask is not None and answers(caller, ask)
    mine = (
        needs_you
        or (user_id is not None and user_id in (ticket.requested_by, ticket.owner_id))
        or (user_id is not None and project.user_id == user_id)
    )
    # A task on an agent's own board is that agent's, not a project's.
    block = agent_block(project.config)
    stuck_reason = _label(ticket, STUCK_LABEL)
    return {
        "id": ticket.id,
        "number": ticket.number,
        "project_id": project.id,
        "project_name": project.name,
        "title": ticket.title,
        "latest_update": ticket.latest_update,
        "stage": stage,
        "state": "done" if done else "in_progress",
        # A task in the board's first stage ("waiting to be picked up") hasn't started
        # until it's moved on or a session works it. Its latest update doesn't say: an edit
        # such as a new priority writes one too.
        "started": done or staffed or ticket.stage_id != stages.initial.id,
        "canceled": done and stage["outcome"] == CANCELLED,
        "requested_by": ticket.requested_by,
        "owner_id": ticket.owner_id,
        "agent": project.name if block is not None else _shown_assignee(ticket, roles),
        "agent_id": project.id if block is not None else None,
        "agent_builtin": _builtin(block),
        "agent_icon": _icon(project, block),
        "target_date": _label(ticket, TARGET_DATE_LABEL),
        "priority": priority_name(ticket.priority),
        "category": _label(ticket, CATEGORY_LABEL),
        # Where the task came from; ``None`` for one filed before sources were recorded.
        "source": task_source(ticket.labels),
        "labels": _shown_labels(ticket, roles),
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
        "ask": ask.view(owner=project.user_id) if ask is not None else None,
        "needs_you": needs_you,
        # Whether the viewer answers the task's own ask or prompt. A waiting sub-task also
        # makes the row need them (``needs_you``), but its question isn't this one.
        "ask_needs_you": needs_you,
        "needs_human": None if done else needs_human(ticket.labels),
        "mine": mine,
        # Flagged with its reason (a hand-off that never arrived), or quiet too long.
        "stuck": not done and (stuck_reason is not None or quiet_too_long(ticket.updated_at, now)),
        "stuck_reason": None if done else stuck_reason,
        # A session working the task right now and what it says it's doing; set for an
        # open task the list read, from the sessions linked to it that the viewer can read.
        "running": False,
        "step": None,
        "worker_session_ids": [],
        # Whether the task (or one of its sub-tasks) is in hand: see ``task_spin``.
        "spinning": False,
    }


def _row_waiting(row: dict[str, Any]) -> bool:
    """Whether a task row waits on a person: a question, a prompt, a hand-off it asks about."""
    hand_off = row["hand_off"]
    return bool(
        row["needs_you"]
        or row["ask"] is not None
        or row["needs_human"] is not None
        or row["approval"] is not None
        or row.get("prompted")
        or (hand_off is not None and hand_off["asking"] is not None)
    )


def _row_spins(
    row: dict[str, Any],
    ticket: Ticket,
    project: Project,
    roles: Roles | None,
    started: bool | None = None,
) -> bool:
    """Whether a task row spins, decided from its own flags by the one rule.

    *started* is the task's own start, before its sub-tasks' progress: a task whose only
    work is a sub-task's spins through that sub-task, not on its own account.
    """
    hand_off = row["hand_off"]
    return spins(
        open_=row["state"] != "done",
        started=started_now(row["started"] if started is None else started, hand_off),
        assigned=assigned_to_agent(ticket.labels, agent_block(project.config) is not None, roles),
        waiting=_row_waiting(row),
        stuck=row["stuck"],
    )


def _unlisted_reads(
    factory: FactoryRuntime,
    sub_tasks: dict[tuple[str, str], list[SubTask]],
    built: dict[tuple[str, str], dict[str, Any]],
    levels: dict[str, int],
    user_id: str | None,
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """The sub-tasks on boards the list doesn't read, as (staffed, prompted): the waiting ones
    a session is linked to, and those whose worker is stopped on a prompt.

    One read of each for all of them, so a parent spins through a sub-task on another board
    only while that sub-task is actually in hand.
    """
    tickets: list[Ticket] = []
    projects: dict[str, Project] = {}
    for subs in sub_tasks.values():
        for sub in subs:
            ticket, project = sub.ticket, sub.project
            if ticket is None or project is None or project.id not in levels:
                continue
            if (project.id, ticket.id) in built:
                continue
            tickets.append(ticket)
            projects[project.id] = project
    if not tickets:
        return set(), set()
    stages = {
        key: project_stages(factory_settings(project.config)) for key, project in projects.items()
    }
    staffed = _staffed_tickets(factory, tickets, stages)
    workers = _task_workers(factory, tickets, stages, user_id)
    return staffed, {key for key, found in workers.items() if found.prompted}


def _task_progress(
    factory: FactoryRuntime,
    projects: dict[str, tuple[Project, int]],
    tickets: list[Ticket],
    all_families: dict[tuple[str, str], TicketFamily],
    settings: dict[str, dict[str, Any]],
    asks: dict[tuple[str, str], Any],
) -> tuple[
    dict[tuple[str, str], TaskProgress | None],
    dict[tuple[str, str], list[SubTask]],
    set[tuple[str, str]],
]:
    """Each listed task's sub-task progress, and the listed tickets that are sub-tasks
    of a task on a board in the list."""
    by_project: dict[str, list[Ticket]] = {}
    for ticket in tickets:
        by_project.setdefault(ticket.project_id, []).append(ticket)
    progress: dict[tuple[str, str], TaskProgress | None] = {}
    sub_tasks: dict[tuple[str, str], list[SubTask]] = {}
    children: set[tuple[str, str]] = set()
    for project_id, listed in by_project.items():
        project = projects[project_id][0]
        families = {ticket.id: all_families[(project_id, ticket.id)] for ticket in listed}
        for ticket_id, family in families.items():
            if family.parent is not None and family.parent.project_id in projects:
                children.add((project_id, ticket_id))
        if not any(family.children for family in families.values()):
            continue
        task_asks = {
            ticket.id: open_ask(
                ticket.labels,
                asks.get((project_id, ticket.id)),
                requested_by=ticket.requested_by,
                owner=project.user_id,
                stage_id=ticket.stage_id,
                settings=settings[project_id],
            )
            for ticket in listed
            if ticket.id in families and families[ticket.id].children
        }
        found, rows = sub_task_progress(
            factory,
            project,
            [ticket for ticket in listed if ticket.id in task_asks],
            families,
            task_asks,
        )
        for ticket_id, value in found.items():
            progress[(project_id, ticket_id)] = value
        for ticket_id, value in rows.items():
            sub_tasks[(project_id, ticket_id)] = value
    return progress, sub_tasks, children


def _staffed_tickets(
    factory: FactoryRuntime, tickets: list[Ticket], stages: dict[str, Stages]
) -> set[tuple[str, str]]:
    """The open tickets in their board's first stage that a session is linked to."""
    waiting = [
        (ticket.project_id, ticket.id)
        for ticket in tickets
        if ticket.stage_id == stages[ticket.project_id].initial.id
    ]
    try:
        totals = _read_or_prefetched(
            waiting, _prefetch_totals(factory), factory.tickets.card_session_totals_across
        )
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        # Without the links every waiting task reads as in progress, as it did before.
        _logger.warning("Could not read task session links (%s)", type(exc).__name__)
        return set(waiting)
    return {key for key, total in totals.items() if total}


def _open_links(
    factory: FactoryRuntime, keys: list[tuple[str, str]]
) -> dict[str, dict[str, list[str]]]:
    """Each board's newest session links for the open cards *keys*, read across boards a page
    at a time. A page that can't be read leaves its cards unlinked, so they show as not running.
    """
    known = _prefetch_links(factory)
    links: dict[tuple[str, str], list[str]] = {key: known[key] for key in keys if key in known}
    missing = [key for key in keys if key not in known]
    for start in range(0, len(missing), TICKET_PAGE_MAX):
        try:
            links.update(
                factory.tickets.card_session_ids_across(missing[start : start + TICKET_PAGE_MAX])
            )
        except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
            # Only this page's cards go unlinked; the pages that read still show their workers.
            _logger.warning("Could not read task workers (%s)", type(exc).__name__)
    by_board: dict[str, dict[str, list[str]]] = {}
    for (project_id, ticket_id), session_ids in links.items():
        by_board.setdefault(project_id, {})[ticket_id] = session_ids
    return by_board


def _read_or_prefetched(
    keys: list[tuple[str, str]],
    known: Mapping[tuple[str, str], Any],
    read: Callable[[list[tuple[str, str]]], dict[tuple[str, str], Any]],
) -> dict[tuple[str, str], Any]:
    """The answers for *keys*: those already read, and the rest from *read*, a page at a time."""
    found = {key: known[key] for key in keys if key in known}
    missing = [key for key in keys if key not in known]
    for start in range(0, len(missing), TICKET_PAGE_MAX):
        found.update(read(missing[start : start + TICKET_PAGE_MAX]))
    return found


def _prefetch_of(factory: FactoryRuntime) -> BoardsPrefetch | None:
    return factory.prefetch if isinstance(factory, _ListReads) else None


def _prefetch_totals(factory: FactoryRuntime) -> Mapping[tuple[str, str], int]:
    prefetch = _prefetch_of(factory)
    return prefetch.totals if prefetch is not None else {}


def _prefetch_links(factory: FactoryRuntime) -> Mapping[tuple[str, str], list[str]]:
    prefetch = _prefetch_of(factory)
    return prefetch.links if prefetch is not None else {}


def _task_workers(
    factory: FactoryRuntime,
    tickets: list[Ticket],
    stages: dict[str, Stages],
    user_id: str | None,
) -> dict[tuple[str, str], TicketWorkers]:
    """The workers of each open task, read as the board's cards read theirs: the links of
    every open card across boards, then one read of every board's sessions."""
    store = factory.conversation_store
    if store is None:
        return {}
    open_keys = [
        (ticket.project_id, ticket.id)
        for ticket in tickets
        if not _stage_view(stages[ticket.project_id], ticket.stage_id)["is_complete"]
    ]
    prefetch = _prefetch_of(factory)
    if (
        prefetch is not None
        and prefetch.user_id == user_id
        and all(key in prefetch.workers for key in open_keys)
    ):
        return {key: prefetch.workers[key] for key in open_keys}
    access = FactoryAccess(
        auth_provider=None, conversation_store=store, permission_store=factory.permission_store
    )
    links = _open_links(factory, open_keys)
    try:
        # Every board's sessions in one read: read per board, the list grew with the boards.
        return boards_ticket_workers(user_id, access, links)
    except Exception:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        # One board's unreadable sessions mustn't stop the others' showing.
        found: dict[tuple[str, str], TicketWorkers] = {}
        for project_id, board in links.items():
            try:
                found.update(boards_ticket_workers(user_id, access, {project_id: board}))
            except Exception as exc:  # noqa: BLE001 -- As above.
                _logger.warning("Could not read task workers (%s)", type(exc).__name__)
        return found


class BoardsPrefetch:
    """What several boards' Tasks lists read alike, read once for all of them.

    A caller that lists each board on its own (the agents' busy poll) passes this to each
    :func:`list_tasks`, which then answers its reads from it, so the boards cost a fixed number
    of reads rather than a few each. A key it lacks is read from the store as usual.
    """

    def __init__(
        self,
        user_id: str | None,
        recent: dict[str, list[tuple[Ticket, TicketFamily]]],
        tickets: dict[tuple[str, str], Ticket],
        projects: dict[str, Project],
        totals: dict[tuple[str, str], int],
        links: dict[tuple[str, str], list[str]],
        workers: dict[tuple[str, str], TicketWorkers],
    ) -> None:
        self.user_id = user_id
        #: Each board's newest tickets, as the board's own list reads them.
        self.recent = recent
        #: The tickets of those boards and of their sub-tasks, by (board id, ticket id).
        self.tickets = tickets
        #: The boards of those tickets, by id, for their sub-tasks' reads.
        self.projects = projects
        self.totals = totals
        self.links = links
        self.workers = workers
        #: One memo of the store reads for every board's list, so what the boards' rows read
        #: alike (asks, receivers, threads, boards) is read once for all of them.
        self.reads: _ListReads | None = None
        #: The prompts of every board's prompted tasks, read together, and which tasks those are.
        self.approvals: dict[tuple[str, str], dict[str, Any]] | None = None
        self.approval_keys: frozenset[tuple[str, str]] = frozenset()


def prefetch_boards(
    factory: FactoryRuntime,
    user_id: str | None,
    projects: Sequence[Project],
    visible: Sequence[tuple[Project, int]] | None = None,
    roles: Mapping[str, Roles] | None = None,
) -> BoardsPrefetch:
    """The shared reads for listing each of *projects* on its own, in a fixed number of reads.

    *visible* is what the lists are passed as the caller's boards; with it the boards' prompts
    are read together too. With the boards' *roles*, their routers' sessions are read together
    for the boards' recovery questions.

    Each part is read on its own, and one that fails is left out, so its lists read it again.
    """
    recent = factory.tickets.list_recent_families_per_board(
        [project.id for project in projects], limit=TASKS_READ_MAX
    )
    tickets = {
        (ticket.project_id, ticket.id): ticket
        for entries in recent.values()
        for ticket, _family in entries
    }
    known_projects: dict[str, Project] = {project.id: project for project in projects}
    try:
        # A sub-task on another board is read with its board, its ticket and its board's project.
        children = {
            (ref.project_id, ref.ticket_id)
            for entries in recent.values()
            for _ticket, family in entries
            for ref in family.children
        } - tickets.keys()
        if children:
            tickets.update(_read_children(factory, children))
            missing = sorted({pid for pid, _ in children} - known_projects.keys())
            if missing:
                known_projects.update(factory.projects(missing))
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        _logger.warning("Could not read sub-tasks together (%s)", type(exc).__name__)
    stages = {
        project_id: project_stages(factory_settings(project.config))
        for project_id, project in known_projects.items()
    }
    waiting = [
        key
        for key, ticket in tickets.items()
        if key[0] in stages and ticket.stage_id == stages[key[0]].initial.id
    ]
    open_keys = [
        key
        for key, ticket in tickets.items()
        if key[0] in stages and not _stage_view(stages[key[0]], ticket.stage_id)["is_complete"]
    ]
    totals: dict[tuple[str, str], int] = {}
    links: dict[tuple[str, str], list[str]] = {}
    workers: dict[tuple[str, str], TicketWorkers] = {}
    try:
        totals = _read_or_prefetched(waiting, {}, factory.tickets.card_session_totals_across)
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        _logger.warning("Could not read task session links (%s)", type(exc).__name__)
    try:
        links = _read_or_prefetched(open_keys, {}, factory.tickets.card_session_ids_across)
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        _logger.warning("Could not read task workers (%s)", type(exc).__name__)
    store = factory.conversation_store
    if store is not None and links:
        by_board: dict[str, dict[str, list[str]]] = {}
        for (project_id, ticket_id), session_ids in links.items():
            by_board.setdefault(project_id, {})[ticket_id] = session_ids
        access = FactoryAccess(
            auth_provider=None, conversation_store=store, permission_store=factory.permission_store
        )
        try:
            workers = boards_ticket_workers(user_id, access, by_board)
        except Exception as exc:  # noqa: BLE001 -- As above.
            _logger.warning("Could not read task workers (%s)", type(exc).__name__)
    prefetch = BoardsPrefetch(
        user_id,
        {project.id: recent.get(project.id, []) for project in projects},
        tickets,
        known_projects,
        totals,
        links,
        workers,
    )
    reads = _ListReads(factory, prefetch)
    try:
        _warm_boards(reads, prefetch, stages)
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        _logger.warning("Could not read the boards' linked tickets (%s)", type(exc).__name__)
    prefetch.reads = reads
    try:
        _warm_board_reads(reads, projects, roles or {})
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        _logger.warning("Could not read the boards' checks (%s)", type(exc).__name__)
    if visible is not None:
        try:
            _prefetch_approvals(reads, prefetch, user_id, visible, stages)
        except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
            # Each board then reads its own, so one failure blanks no more than it did.
            prefetch.approvals = None
            _logger.warning("Could not read the boards' prompts (%s)", type(exc).__name__)
    return prefetch


def _warm_board_reads(
    reads: _ListReads, projects: Sequence[Project], roles: Mapping[str, Roles]
) -> None:
    """Read what each agent board's list checks on its own, its Lead, its router's session
    and its budget, for every board at once rather than in each board's own list."""
    from omnigent.omni_agents.budget import limit_of, read_budgets

    agents = [project for project in projects if agent_block(project.config) is not None]
    # Cached a few seconds, which each board's own read then finds.
    read_budgets(reads, [project for project in agents if limit_of(project) is not None])
    reads.projects_active(agents)
    sessions = [
        session_id
        for project in agents
        if (board := roles.get(project.id)) is not None
        and board.router is not None
        and (session_id := board.sessions.get(board.router)) is not None
    ]
    reads.read_project_sessions(sessions, label_keys=(PROJECT_IDENTITY_LABEL_KEY,))


def _warm_boards(reads: _ListReads, prefetch: BoardsPrefetch, stages: dict[str, Stages]) -> None:
    """Warm *reads* with what every prefetched board's list reads, as each list warms its own."""
    entries = [entry for found in prefetch.recent.values() for entry in found]
    families = {(ticket.project_id, ticket.id): family for ticket, family in entries}
    for ticket, family in entries:
        reads.tickets.seed("get_ticket", (ticket.project_id, ticket.id), ticket)
        reads.tickets.seed("get_family", (ticket.project_id, ticket.id), family)
    reads.read_sub_task_boards(families)
    listed = [ticket for ticket, _family in entries if ticket.project_id in stages]
    _read_linked_items(reads, listed, stages)
    _warm_reads(reads, listed, families)


def _prefetch_approvals(
    reads: _ListReads,
    prefetch: BoardsPrefetch,
    user_id: str | None,
    visible: Sequence[tuple[Project, int]],
    stages: dict[str, Stages],
) -> None:
    """Read the prompts every prefetched board's own list reads, for all the boards at once.

    A board's list picks its tasks as :func:`list_tasks` does, so its answer is what its own
    read would be; a board not in *visible* is left to read its own.
    """
    from omnigent.factory.task_approvals import pending_approvals

    boards = {project.id: (project, level) for project, level in visible}
    prompted = [
        ticket
        for board_id, entries in prefetch.recent.items()
        if board_id in boards and board_id in stages
        for ticket, _family in entries
        if prompts_go_to(boards[board_id][0], boards[board_id][1], ticket, user_id)
        and not _stage_view(stages[board_id], ticket.stage_id)["is_complete"]
    ]
    prefetch.approvals = pending_approvals(
        cast(FactoryRuntime, reads),
        user_id,
        prompted,
        strict=True,
        theirs={
            (ticket.project_id, ticket.id): boards[ticket.project_id][0]
            for ticket in prompted
            if agent_block(boards[ticket.project_id][0].config) is not None
        },
    )
    prefetch.approval_keys = frozenset((ticket.project_id, ticket.id) for ticket in prompted)


def _read_children(
    factory: FactoryRuntime, children: set[tuple[str, str]]
) -> dict[tuple[str, str], Ticket]:
    """The tickets of *children*, as (board id, ticket id), read across boards a page at a time."""
    found: dict[tuple[str, str], Ticket] = {}
    ids = sorted({ticket_id for _pid, ticket_id in children})
    board_ids = sorted({pid for pid, _ticket_id in children})
    for start in range(0, len(ids), TICKET_READ_MAX):
        read = factory.tickets.get_tickets_across(board_ids, ids[start : start + TICKET_READ_MAX])
        for ticket in read.values():
            if (ticket.project_id, ticket.id) in children:
                found[(ticket.project_id, ticket.id)] = ticket
    return found


def _with_progress(
    row: dict[str, Any],
    progress: TaskProgress | None,
    sub_tasks: list[SubTask],
    user_id: str | None,
    levels: dict[str, int],
) -> None:
    """Fold a task's sub-tasks into its row: its progress, and a sub-task's question
    or stall counts as the task's."""
    row["progress"] = progress_view(progress)
    row["waiting_on"] = None
    row["waiting_on_all"] = []
    if progress is None:
        return
    # Its sub-tasks are planned work, so the task is under way.
    row["started"] = True
    if row["state"] != "done":
        # Every waiting sub-task, in the task's own order, so each question keeps its place.
        waiting = [
            {
                **sub_task.ref.view(),
                "number": sub_task.ticket.number,
                "title": sub_task.ticket.title,
                "ask": sub_task.ask.view(owner=sub_task.project.user_id)
                if sub_task.ask is not None and sub_task.project is not None
                else None,
                "needs_human": needs_human(sub_task.ticket.labels),
            }
            for sub_task in sub_tasks
            if sub_task.ticket is not None and sub_task_needs(sub_task, user_id, levels)
        ]
        if waiting:
            row["needs_you"] = True
            row["mine"] = True
            row["waiting_on"] = waiting[0]
            row["waiting_on_all"] = waiting
        if progress.state == "stuck":
            row["stuck"] = True


def _sub_task_rows(
    sub_tasks: list[SubTask],
    built: dict[tuple[str, str], dict[str, Any]],
    levels: dict[str, int],
    user_id: str | None,
    now: int,
    settings: dict[str, dict[str, Any]],
    stages: dict[str, Stages],
    roles: dict[str, Roles],
    staffed_elsewhere: set[tuple[str, str]],
    prompted_elsewhere: set[tuple[str, str]],
) -> list[dict[str, Any]]:
    """A task's sub-tasks as rows of the list, in the task's order, from what's read.

    One level deep: a sub-task's own sub-tasks show in it, not here. A sub-task the list
    read is its own row; another is built from the sub-task read, without its sessions,
    prompts or budget.
    """
    rows: list[dict[str, Any]] = []
    for sub_task in sub_tasks:
        ticket, project = sub_task.ticket, sub_task.project
        # The sub-tasks were read without a visibility check, so this gate is what keeps
        # a board the viewer can't read out; its sub-tasks still count in the progress.
        if ticket is None or project is None or project.id not in levels:
            continue
        listed = built.get((project.id, ticket.id))
        if listed is not None:
            rows.append(
                copy.deepcopy({key: value for key, value in listed.items() if key != "sub_tasks"})
            )
            continue
        board = settings.get(project.id)
        if board is None:
            board = factory_settings(project.config)
        row = _task_row(
            ticket,
            project,
            levels[project.id],
            stages.get(project.id) or project_stages(board),
            board,
            None,
            user_id,
            now,
            roles.get(project.id),
            (project.id, ticket.id) in staffed_elsewhere,
        )
        ask = sub_task.ask if row["state"] != "done" else None
        row["ask"] = ask.view(owner=project.user_id) if ask is not None else None
        # The same test as a listed row's: the ask is one the viewer answers.
        row["needs_you"] = ask is not None and answers(
            FactoryCaller(user_id, project, levels[project.id]), ask
        )
        row["ask_needs_you"] = row["needs_you"]
        row["mine"] = row["mine"] or row["needs_you"]
        if project.id not in roles and names_a_role(ticket.labels):
            # Its board's roles weren't read, so a raw role id isn't shown as its agent.
            row["agent"] = None
        row.update(
            via=None,
            hand_off=None,
            task_project=None,
            progress=None,
            waiting_on=None,
            approval=None,
            paused=None,
        )
        row["prompted"] = (project.id, ticket.id) in prompted_elsewhere
        row["spinning"] = _row_spins(row, ticket, project, roles.get(project.id))
        rows.append(row)
    return rows


def _receiver_sub_task(
    receiver: Ticket,
    waiting: dict[str, Any] | None,
    visible: dict[str, Project],
    built: dict[tuple[str, str], dict[str, Any]],
    levels: dict[str, int],
    user_id: str | None,
    now: int,
    settings: dict[str, dict[str, Any]],
    stages: dict[str, Stages],
    roles: dict[str, Roles],
) -> list[dict[str, Any]]:
    """A hand-off's receiving ticket as its row's one sub-task, from the ticket already read.

    Its question is the one the row's waiting entry already read, only when that asks on the
    receiver itself and the viewer answers it.
    """
    ref = TicketRef(receiver.project_id, receiver.id)
    sub_task = SubTask(
        ref=ref,
        ticket=receiver,
        stage=None,
        first_stage=False,
        ask=None,
        editable=False,
        project=visible.get(receiver.project_id),
    )
    rows = _sub_task_rows(
        [sub_task], built, levels, user_id, now, settings, stages, roles, set(), set()
    )
    if (
        rows
        and (ref.project_id, ref.ticket_id) not in built
        and waiting is not None
        and (waiting["project_id"], waiting["ticket_id"]) == (ref.project_id, ref.ticket_id)
    ):
        rows[0].update(ask=copy.deepcopy(waiting["ask"]), needs_you=True, mine=True)
        # Its question is the viewer's to answer, which is waiting on a person.
        rows[0]["spinning"] = False
    return rows


def _builtin(block: dict[str, Any] | None) -> str | None:
    builtin = block.get("builtin") if block is not None else None
    return builtin if isinstance(builtin, str) and builtin else None


def _icon(project: Project, block: dict[str, Any] | None) -> str | None:
    from omnigent.server.omni_agents import agent_icon

    return (
        agent_icon(project.id, _builtin(block), block.get("icon")) if block is not None else None
    )


def _receiving_agent(
    factory: FactoryRuntime,
    ticket: Ticket,
    hand_off: dict[str, Any],
    receiver: Ticket | None,
    agents_by_name: dict[str, list[Project]],
) -> dict[str, str | None]:
    """The agent a task was handed to, so its row can show who has it and open its chat."""
    from omnigent.omni_agents.hand_offs import hand_off_delivered

    store = factory.conversation_store
    thread_id = hand_off["session_id"]
    board_id = receiver.project_id if receiver is not None else None
    if board_id is None and thread_id is not None and store is not None:
        thread = store.get_conversation(thread_id)
        board_id = thread.project_id if thread is not None else None
    if board_id is None:
        # An undelivered hand-off has neither. Its name is the only clue, so it counts only
        # when one visible agent has exactly that name: then the row names the same agent.
        named = agents_by_name.get(hand_off["agent"], [])
        if len(named) != 1:
            return {"agent_id": None, "agent_icon": None, "agent_builtin": None}
        block = agent_block(named[0].config)
        return {
            "agent_id": named[0].id,
            "agent_icon": _icon(named[0], block),
            "agent_builtin": _builtin(block),
        }
    board = factory.project(board_id, refresh_gate=False) if board_id else None
    block = agent_block(board.config) if board is not None else None
    if board is None or block is None:
        return {"agent_id": None, "agent_icon": None, "agent_builtin": None}
    # The thread label is writable from the board: the request the server sent there proves
    # it, and before that its board is only taken when it's the agent the row names.
    trusted = (
        receiver is not None
        or agent_name(board.name, board.config) == hand_off["agent"]
        or hand_off_delivered(factory, ticket.id, thread_id)
    )
    if not trusted:
        return {"agent_id": None, "agent_icon": None, "agent_builtin": None}
    return {
        "agent_id": board.id,
        "agent_icon": _icon(board, block),
        "agent_builtin": _builtin(block),
    }


def _agent_entry(project: Project, level: int, block: dict[str, Any]) -> dict[str, Any]:
    description = block.get("description")
    return {
        "id": project.id,
        "name": project.name,
        "description": description if isinstance(description, str) else "",
        "builtin": _builtin(block),
        "icon": _icon(project, block),
        "can_file": level >= LEVEL_EDIT,
    }


def _task_project(ticket: Ticket, visible: dict[str, Project]) -> dict[str, str] | None:
    """The project a task is realized through, when the viewer can open it.

    The task's label names it and the project's config names the task back, so a
    label pointed elsewhere links nowhere.
    """
    from omnigent.omni_agents.task_projects import linked_task, task_project_id

    project_id = task_project_id(ticket)
    project = visible.get(project_id) if project_id else None
    if project is None or linked_task(project) != (ticket.project_id, ticket.id):
        return None
    return {"id": project.id, "name": project.name}


def _linked_task(
    factory: FactoryRuntime, project: Project, visible: list[tuple[Project, int]]
) -> tuple[Ticket, TicketFamily] | None:
    """The task *project* realizes, with its family, when the caller can see its board.

    Both ends must name each other, as :func:`_task_project` requires.
    """
    from omnigent.omni_agents.task_projects import linked_task, task_project_id

    if agent_block(project.config) is not None:
        return None
    link = linked_task(project)
    if link is None or link[0] == project.id:
        return None
    board, ticket_id = link
    if not any(candidate.id == board for candidate, _level in visible):
        return None
    ticket = factory.tickets.get_ticket(board, ticket_id)
    if ticket is None or task_project_id(ticket) != project.id:
        return None
    family = factory.tickets.get_family(board, ticket_id)
    return ticket, family if family is not None else TicketFamily(None, [])


def _visible_entry(visible: list[tuple[Project, int]], ticket: Ticket) -> tuple[Project, int]:
    return next(entry for entry in visible if entry[0].id == ticket.project_id)


class ListPhases:
    """Seconds each step of one Tasks list took, and the statements it ran when *statements*
    counts them, for its response's Server-Timing header.

    The list's cost depends on the boards' data and the database's distance, so only the
    deployed app shows which step is slow, and whether for many statements or slow ones.
    """

    def __init__(self, statements: StatementCount | None = None) -> None:
        self.seconds: dict[str, float] = {}
        #: Statements each step ran, when counted.
        self.statements: dict[str, int] = {}
        self._count = statements
        self._started = self._since = time.perf_counter()
        self._first = self._counted = statements.value if statements is not None else 0

    def mark(self, name: str) -> None:
        """Add the time and statements since the previous mark to *name*'s totals."""
        now = time.perf_counter()
        self.seconds[name] = self.seconds.get(name, 0.0) + now - self._since
        self._since = now
        if self._count is not None:
            counted = self._count.value
            self.statements[name] = self.statements.get(name, 0) + counted - self._counted
            self._counted = counted

    def header(self) -> str:
        """Each step's entry, e.g. ``receivers;dur=1503;desc="n=12"``; with counts, then the
        whole read's as ``total``."""
        if self._count is None:
            return ", ".join(
                f"{name};dur={seconds * 1000:.0f}" for name, seconds in self.seconds.items()
            )
        entries = [
            f'{name};dur={seconds * 1000:.0f};desc="n={self.statements.get(name, 0)}"'
            for name, seconds in self.seconds.items()
        ]
        elapsed = time.perf_counter() - self._started
        entries.append(
            f'total;dur={elapsed * 1000:.0f};desc="n={self._count.value - self._first}"'
        )
        return ", ".join(entries)


def _read_linked_items(
    reads: _ListReads, tickets: list[Ticket], stages: dict[str, Stages]
) -> None:
    """Read the chat items every open hand-off row's receiver lookup reads, in one batch."""
    from omnigent.omni_agents.hand_off_link import linked_item_refs

    store = reads.conversation_store
    if store is None:
        return
    refs = [
        ref
        for ticket in tickets
        if not _stage_view(stages[ticket.project_id], ticket.stage_id)["is_complete"]
        for ref in linked_item_refs(ticket)
        if not store.has("get_item", ref)
    ]
    if not refs:
        return
    _seed_items(store, refs)


def _seed_items(store: Any, refs: list[tuple[str, str]]) -> None:
    """Read the chat items *refs* in one read, which their own reads then answer. A ref whose
    conversation id is malformed is left to its own read."""
    refs = [ref for ref in refs if parse_id(ref[0]) is not None]
    if not refs:
        return
    found = store.get_items(refs)
    for ref in refs:
        # Found under the conversation's stored spelling, which a label's may differ from.
        store.seed("get_item", ref, found.get((parse_id(ref[0]), ref[1])))


def _warm_hand_off_reads(store: Any, tickets: Sequence[Ticket]) -> None:
    """Read the agents' threads and the handing chats that open *tickets*' hand-off views
    read, every ticket's together, then the threads an acknowledged one reads next.

    Only warms the list's memo, as :func:`_warm_reads` does.
    """
    from omnigent.omni_agents.hand_offs import hand_off_batch_reads, hand_off_page_reads

    if not isinstance(store, _ListedConversations) or not tickets:
        return
    try:
        first = [(ticket, hand_off_page_reads(ticket)) for ticket in tickets]
        store.read_item_pages(read for _ticket, reads in first for read in reads)
        # Only a chat the batch read is looked through here, so one that fails is read, and
        # reported, by its row alone.
        acknowledged = [
            ticket for ticket, reads in first if len(reads) == 2 and store.has_items(*reads[1])
        ]
        store.read_item_pages(
            read for ticket in acknowledged for read in hand_off_batch_reads(store, ticket)
        )
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        _logger.warning("Could not read the hand-offs' threads (%s)", type(exc).__name__)


def _warm_reads(
    reads: _ListReads, tickets: Sequence[Ticket], families: Mapping[tuple[str, str], TicketFamily]
) -> None:
    """Read what the rows' hand-off, receiver and ask lookups read, a batch per kind across
    boards, so each row's own read is answered rather than made one row at a time.

    Only warms the list's memo: a row reads exactly what it read before, so a part that
    fails here is read by the rows as usual.
    """
    from omnigent.omni_agents.hand_off_link import ASKING_SUB_TASKS, link_of
    from omnigent.omni_agents.hand_offs import HAND_OFF_THREAD_LABEL, hand_off_item_id

    store = reads.conversation_store
    listed = reads.tickets
    children = [
        (ref.project_id, ref.ticket_id) for family in families.values() for ref in family.children
    ]
    listed.read_families(children)
    # A handed-off row reads its agent's thread for the agent's board, open or done.
    handed = {
        (ticket.id, thread)
        for ticket in tickets
        if _label(ticket, HANDED_OFF_LABEL) is not None
        and (thread := _label(ticket, HAND_OFF_THREAD_LABEL)) is not None
    }
    threads = {thread for _ticket_id, thread in handed if parse_id(thread) is not None}
    if store is not None and threads:
        store.read_conversations(threads)
        # And the request delivered there, which a row's agent is confirmed by.
        delivered = [
            ref
            for ticket_id, thread in sorted(handed)
            if not store.has("get_item", ref := (thread, hand_off_item_id(ticket_id, thread)))
        ]
        if delivered:
            _seed_items(store, delivered)
        reads.read_boards(
            thread.project_id
            for thread_id in threads
            if (thread := store.get_conversation(thread_id)) is not None and thread.project_id
        )
    # A linked row reads its receiver, the receiver's sub-tasks for a question, and their boards.
    receivers = [ref for ticket in tickets if (ref := link_of(ticket)) is not None]
    listed.read_families(receivers)
    receiver_children = [
        (ref.project_id, ref.ticket_id)
        for card in receivers
        if (family := listed.get_family(*card)) is not None
        for ref in family.children[:ASKING_SUB_TASKS]
    ]
    listed.read_families(receiver_children)
    cards = [
        *((ticket.project_id, ticket.id) for ticket in tickets),
        *children,
        *receivers,
        *receiver_children,
    ]
    reads.read_boards(project_id for project_id, _ in [*receivers, *receiver_children])
    # Every open ask the rows, their sub-tasks and their receivers read, in one read.
    listed.read_asks(
        (ticket.project_id, ticket.id)
        for card in dict.fromkeys(cards)
        if (ticket := listed.get_ticket(*card)) is not None
        and needs_human(ticket.labels) is not None
    )


#: The agent chat's task filters, for one agent's board.
AgentTaskFilter = Literal["mine", "projects", "all"]


def list_tasks(
    factory: FactoryRuntime,
    user_id: str | None,
    *,
    show: Literal["mine", "all"] = "mine",
    done_days: int = 7,
    project_id: str | None = None,
    agent_filter: AgentTaskFilter | None = None,
    category: str | None = None,
    source: str | None = None,
    own_board: bool = False,
    phases: ListPhases | None = None,
    visible: Sequence[tuple[Project, int]] | None = None,
    known_roles: Mapping[str, Roles] | None = None,
    prefetch: BoardsPrefetch | None = None,
) -> dict[str, Any]:
    """The caller's Tasks list: one ticket read across all their projects.

    *own_board* reads only *project_id*'s own tickets, without the boards it carries or the
    central Omni's, for a caller that needs one board's answer cheaply. The sub-tasks and
    hand-offs of those tickets still count wherever they sit.

    *project_id* narrows it to one board, such as an agent's admin board in its chat;
    a board the caller can't see reads as empty. A project that realizes an agent's
    task also lists that task, which its own sub-tasks fold into, as the board shows
    it at the top. An agent's board also carries the
    tasks of the agents it made that the caller can see, each marked ``via`` that
    agent's name: the creator handed that work over but still answers for it. The
    caller's own Omni is the central list: the Tasks page's Mine across every board
    they can see, each other board's rows marked ``via`` it, so a shared agent's
    question for them is in its Waiting on you too.

    *agent_filter* is the agent chat's filter over *project_id*, in place of *show*:
    ``mine`` is the tasks the caller requested; ``projects`` is sub-tasks whose task
    is on another board the caller can see; ``all`` is every task the caller can see there:
    the whole board for its Managers, both of the others for anyone else.

    *category* keeps only the listed tasks in that category, matched ignoring case and
    spacing; a milestone's own category doesn't list it. *source* keeps only the listed
    tasks whose source is that kind, such as ``slack``; one with no source never matches.

    *prefetch* answers the reads several boards share, from :func:`prefetch_boards`; a read it
    lacks is made as usual.

    :raises OmnigentError: ``INVALID_INPUT`` for *agent_filter* without *project_id*.
    """
    if agent_filter is not None and project_id is None:
        raise OmnigentError("A task filter needs a project", code=ErrorCode.INVALID_INPUT)
    phases = phases or ListPhases()
    shared = prefetch.reads if prefetch is not None else None
    # Several boards' lists in one request share one memo, warmed for all of them at once.
    reads = (
        shared
        if shared is not None and shared._factory is factory
        else _ListReads(factory, prefetch)
    )
    factory = cast(FactoryRuntime, reads)
    # A caller that scans many boards passes the one read of what the caller can see.
    visible = list(visible) if visible is not None else factory.task_projects(user_id)
    phases.mark("projects")
    if project_id is not None and all(project.id != project_id for project, _level in visible):
        # A board shared past the first shared page is still the one the caller asked for.
        visible.extend(factory.visible_projects(user_id, [project_id]).values())
    projects = {
        project.id: (project, level)
        for project, level in visible
        if project_id is None or project.id == project_id
    }
    # Everyone's requests on the board are its Managers' to see, not its Editors'.
    sees_everyones = project_id in projects and projects[project_id][1] >= LEVEL_MANAGE
    via: dict[str, str] = {}
    omni_mine = False
    # Another board's one ticket a project lists: the task the project realizes.
    linked: tuple[Ticket, TicketFamily] | None = None
    if project_id is not None and project_id in projects:
        creator = projects[project_id][0]
        # Only the project page's list carries it; the agent chat's filters read agent boards.
        linked = _linked_task(factory, creator, visible) if agent_filter is None else None
        if linked is not None:
            projects.setdefault(linked[0].project_id, _visible_entry(visible, linked[0]))
        carried = [] if own_board else visible
        for project, level in carried:
            block = agent_block(project.config)
            # A created agent always shares its creator's owner; anything else claiming
            # the creator in its config isn't one of its agents.
            if (
                block is not None
                and block.get("created_by") == project_id
                and project.id != project_id
                and project.user_id == creator.user_id
            ):
                projects[project.id] = (project, level)
                via[project.id] = project.name
        # The caller's own Omni is the central list: the Tasks page's Mine across every
        # board they can see, each other board's rows marked via it.
        omni_mine = (
            not own_board
            and creator.user_id == user_id
            and _builtin(agent_block(creator.config)) == OMNI_BUILTIN
        )
        if omni_mine:
            for project, level in visible:
                if project.id not in projects:
                    projects[project.id] = (project, level)
                    via[project.id] = project.name
    linked_board = linked[0].project_id if linked is not None else None
    recent_keys = [key for key in projects if key != linked_board]
    if prefetch is not None and len(recent_keys) == 1 and recent_keys[0] in prefetch.recent:
        recent = list(prefetch.recent[recent_keys[0]])
    else:
        recent = factory.tickets.list_recent_families_across(recent_keys, limit=TASKS_READ_MAX)
    truncated = len(recent) >= TASKS_READ_MAX
    phases.mark("tickets")
    if linked is not None:
        recent = sorted([*recent, linked], key=lambda entry: -entry[0].updated_at)
    tickets = [ticket for ticket, _family in recent]
    families = {(ticket.project_id, ticket.id): family for ticket, family in recent}
    for ticket, family in recent:
        reads.tickets.seed("get_ticket", (ticket.project_id, ticket.id), ticket)
        reads.tickets.seed("get_family", (ticket.project_id, ticket.id), family)
    reads.read_sub_task_boards(families)
    now = now_epoch()
    settings = {key: factory_settings(project.config) for key, (project, _) in projects.items()}
    stages = {key: project_stages(value) for key, value in settings.items()}
    _read_linked_items(reads, tickets, stages)
    try:
        _warm_reads(reads, tickets, families)
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        # The rows read what wasn't warmed themselves, as they did before.
        _logger.warning(
            "Could not read the list's linked tickets together (%s)", type(exc).__name__
        )
    asked: dict[str, list[str]] = {}
    for ticket in tickets:
        if needs_human(ticket.labels) is not None:
            asked.setdefault(ticket.project_id, []).append(ticket.id)
    # Only boards with a task assigned to a role read their roles, to show its name and to
    # tell a live role's task from a retired or missing one.
    roled = {ticket.project_id for ticket in tickets if names_a_role(ticket.labels)}
    known = known_roles or {}
    read_roles = project_roles_many(
        factory.identities, [projects[key][0] for key in roled if key not in known]
    )
    roles = {key: known[key] if key in known else read_roles[key] for key in roled}
    # Only boards with an open ask are read again, for the ask's routing.
    asks: dict[tuple[str, str], Any] = {}
    for project_id, ticket_ids in asked.items():
        for ticket_id, event in factory.tickets.card_asks(project_id, ticket_ids).items():
            asks[(project_id, ticket_id)] = event
    phases.mark("asks")
    staffed = _staffed_tickets(factory, tickets, stages)
    phases.mark("staffed")
    progress, sub_tasks, children = _task_progress(
        factory, projects, tickets, families, settings, asks
    )
    phases.mark("progress")
    # A sub-task on another board is an agent's only if its role still is, so that board's
    # roles are read too.
    sub_task_boards = {
        sub.project.id: sub.project
        for subs in sub_tasks.values()
        for sub in subs
        if sub.ticket is not None
        and sub.project is not None
        and sub.project.id not in roles
        and names_a_role(sub.ticket.labels)
    }
    read_roles = project_roles_many(
        factory.identities,
        [board for key, board in sub_task_boards.items() if key not in known],
    )
    for key in sub_task_boards:
        roles[key] = known[key] if key in known else read_roles[key]
    levels = {project.id: level for project, level in visible}
    visible_by_id = {project.id: project for project, _level in visible}
    agents_by_name: dict[str, list[Project]] = {}
    for project, _level in visible:
        if agent_block(project.config) is not None:
            agents_by_name.setdefault(agent_name(project.name, project.config), []).append(project)
    built: dict[tuple[str, str], dict[str, Any]] = {}
    from omnigent.omni_agents.budget import limit_of, paused_reason, read_budgets

    # Agents at their monthly limit hold their open tasks; their spend is read together.
    listed_boards = {ticket.project_id for ticket in tickets}
    budgets = read_budgets(
        factory,
        [
            project
            for key, (project, _) in projects.items()
            if key in listed_boards and limit_of(project) is not None
        ],
    )
    done_since = now - max(done_days, 0) * DAY_SECONDS
    from omnigent.omni_agents.hand_off_link import asking_of, hand_off_waiting, linked_receiver
    from omnigent.omni_agents.hand_offs import (
        hand_off_sent_at,
        hand_off_stall_reason,
        hand_off_view,
    )

    sessions = factory.conversation_store
    from omnigent.factory.task_approvals import pending_approvals
    from omnigent.omni_agents.failure_watch import asks_only_for_prompt

    prompted = [
        ticket
        for ticket in tickets
        if prompts_go_to(
            projects[ticket.project_id][0], projects[ticket.project_id][1], ticket, user_id
        )
        and not _stage_view(stages[ticket.project_id], ticket.stage_id)["is_complete"]
    ]
    prompted_keys = {(ticket.project_id, ticket.id) for ticket in prompted}
    if (
        prefetch is not None
        and prefetch.approvals is not None
        and prefetch.user_id == user_id
        and prompted_keys <= prefetch.approval_keys
    ):
        approvals = {
            key: copy.deepcopy(value)
            for key, value in prefetch.approvals.items()
            if key in prompted_keys
        }
    else:
        approvals = pending_approvals(
            factory,
            user_id,
            prompted,
            theirs={
                (ticket.project_id, ticket.id): projects[ticket.project_id][0]
                for ticket in prompted
                if agent_block(projects[ticket.project_id][0].config) is not None
            },
        )
    phases.mark("approvals")
    # Each task's own start, before its sub-tasks' progress makes it read as started.
    own_started: dict[tuple[str, str], bool] = {}
    receiver_of: dict[tuple[str, str], tuple[str, str]] = {}
    receivers: dict[tuple[str, str], Ticket] = {}
    # The viewer-answerable question down each hand-off, as its waiting entry shows it.
    hand_off_waits: dict[tuple[str, str], dict[str, Any]] = {}
    asked_down_hand_off: set[tuple[str, str]] = set()
    prepared: list[tuple[Ticket, dict[str, Any], Ticket | None, Any]] = []
    for ticket in tickets:
        project, level = projects[ticket.project_id]
        row = _task_row(
            ticket,
            project,
            level,
            stages[ticket.project_id],
            settings[ticket.project_id],
            asks.get((ticket.project_id, ticket.id)),
            user_id,
            now,
            roles.get(ticket.project_id),
            (ticket.project_id, ticket.id) in staffed,
        )
        own_started[(ticket.project_id, ticket.id)] = row["started"]
        row["via"] = via.get(ticket.project_id)
        phases.mark("rows")
        receiver = None if row["state"] == "done" else linked_receiver(factory, ticket)
        asking = asking_of(factory, receiver) if receiver is not None else None
        phases.mark("receivers")
        prepared.append((ticket, row, receiver, asking))
    if sessions is not None:
        _warm_hand_off_reads(
            sessions,
            [
                ticket
                for ticket, row, receiver, _asking in prepared
                if row["state"] != "done"
                and (receiver is None or not receiver.number)
                and _label(ticket, HANDED_OFF_LABEL) is not None
            ],
        )
        phases.mark("hand_offs")
    for ticket, row, receiver, asking in prepared:
        # A finished task's hand-off is history: no progress or stall to read, only who did it,
        # so its row keeps naming that agent.
        hand_off = (
            hand_off_view(ticket, None, now)
            if row["state"] == "done"
            else hand_off_view(ticket, sessions, now, receiver=receiver, asking=asking)
        )
        if receiver is not None:
            # Re-sent or re-recorded hand-offs of one request link to one receiving ticket.
            receiver_of[(ticket.project_id, ticket.id)] = (receiver.project_id, receiver.id)
            receivers[(ticket.project_id, ticket.id)] = receiver
        if hand_off is not None:
            hand_off.update(_receiving_agent(factory, ticket, hand_off, receiver, agents_by_name))
            if row["state"] == "done" and hand_off["agent_id"] is None:
                # It carries only who did the work; unconfirmed, the task's own agent shows.
                hand_off = None
        row["hand_off"] = hand_off
        if hand_off is not None and hand_off["started"]:
            # The agent it was handed to is working it, so the row mustn't say otherwise.
            row["started"] = True
        if hand_off is not None and hand_off["stalled"] and row["stuck_reason"] is None:
            # The failure watch labels it within a pass; the list says so already.
            row["stuck"] = True
            row["stuck_reason"] = hand_off_stall_reason(
                hand_off["agent"], now - hand_off_sent_at(ticket)
            )
        phases.mark("hand_offs")
        row["task_project"] = _task_project(ticket, visible_by_id)
        _with_progress(
            row,
            progress.get((ticket.project_id, ticket.id)),
            sub_tasks.get((ticket.project_id, ticket.id), []),
            user_id,
            levels,
        )
        waiting = (
            hand_off_waiting(factory, hand_off["asking"], user_id, levels)
            if hand_off is not None and hand_off["asking"] is not None
            else None
        )
        phases.mark("waits")
        if waiting is not None:
            hand_off_waits[(ticket.project_id, ticket.id)] = waiting
            # The agent it was handed to asks the person, so their own task waits on them.
            if not row["needs_you"]:
                # Not the row's own state: repeats of one request still show as one row.
                asked_down_hand_off.add((ticket.project_id, ticket.id))
            ref = (waiting["project_id"], waiting["ticket_id"])
            if all(
                (entry["project_id"], entry["ticket_id"]) != ref for entry in row["waiting_on_all"]
            ):
                row["waiting_on_all"] = [*row["waiting_on_all"], waiting]
            row["waiting_on"] = row["waiting_on"] or waiting
            row["needs_you"] = True
            row["mine"] = True
        # An ask on the ticket is what the row asks first; the prompt shows once it's answered.
        # The watch's ask about the prompt points at the prompt, so the prompt shows instead.
        prompt_ask = row["ask"] is not None and asks_only_for_prompt(ticket.labels)
        approval = (
            approvals.get((ticket.project_id, ticket.id))
            if (row["ask"] is None or prompt_ask) and row["state"] != "done"
            else None
        )
        if approval is not None and prompt_ask:
            row["ask"] = None
        row["approval"] = approval
        if approval is not None:
            row["needs_you"] = True
            row["ask_needs_you"] = True
            row["mine"] = True
        row["paused"] = paused_reason(
            ticket,
            done=row["state"] == "done",
            waiting=row["needs_human"] is not None,
            budget=budgets.get(ticket.project_id),
        )
        built[(ticket.project_id, ticket.id)] = row
    phases.mark("rows")
    # A sub-task that's the viewer's makes its task theirs too.
    for key in children:
        parent = families[key].parent
        assert parent is not None
        task_row = built.get((parent.project_id, parent.ticket_id))
        if task_row is None:
            continue
        if built[key]["mine"]:
            task_row["mine"] = True
        approval = built[key]["approval"]
        if (
            approval is not None
            and task_row["state"] != "done"
            and task_row["approval"] is None
            and task_row["ask"] is None
            and task_row["waiting_on"] is None
        ):
            # A sub-task's worker stopped on a prompt stops its task too.
            task_row["approval"] = approval
            task_row["needs_you"] = True
            task_row["ask_needs_you"] = True
    # Read over every row, shown or not, so each answer covers what the viewer may act on.
    parents = {}
    for key in children:
        parent = families[key].parent
        assert parent is not None
        parents[key] = (parent.project_id, parent.ticket_id)
    phases.mark("rows")
    recovery_asks = not_started_asks(
        factory,
        projects,
        built,
        children,
        user_id,
        parents=parents,
        known_roles={**known, **roles},
    )
    phases.mark("recovery_asks")

    def from_my_projects(ticket: Ticket) -> bool:
        parent = families[(ticket.project_id, ticket.id)].parent
        return (
            parent is not None
            and parent.project_id not in projects
            and parent.project_id in levels
        )

    def filtered(ticket: Ticket) -> bool:
        row = built[(ticket.project_id, ticket.id)]
        if omni_mine:
            # The same rule as the Tasks page's Mine, so the two lists can't drift apart.
            return row["mine"]
        if agent_filter is None:
            return show == "all" or row["mine"]
        # A question for the caller is theirs under any filter, for Waiting on you.
        if row["needs_you"]:
            return True
        requested = user_id is not None and user_id in (ticket.requested_by, ticket.owner_id)
        if agent_filter == "mine":
            return requested
        if agent_filter == "projects":
            return from_my_projects(ticket)
        return sees_everyones or requested or from_my_projects(ticket)

    def shown(ticket: Ticket) -> bool:
        row = built[(ticket.project_id, ticket.id)]
        if not filtered(ticket):
            return False
        return not (row["state"] == "done" and (done_days == 0 or ticket.updated_at < done_since))

    emitted = {
        (ticket.project_id, ticket.id)
        for ticket in tickets
        if (ticket.project_id, ticket.id) not in children and shown(ticket)
    }
    rows = []
    claimed: set[tuple[str, str]] = set()

    def own_state(key: tuple[str, str]) -> bool:
        row = built[key]
        return bool(
            row["ask"] is not None
            or row["approval"] is not None
            or (row["needs_you"] and key not in asked_down_hand_off)
            or row["stuck"]
        )

    own_targets = {
        target for key, target in receiver_of.items() if key in emitted and own_state(key)
    }
    # The agent's own ticket for a handed-off task is part of that task's row, the way a
    # sub-task is, so the person sees one row per thing they asked for.
    folded = {
        target
        for key, target in receiver_of.items()
        if key in emitted and target in emitted and target not in receiver_of
    }
    for ticket in tickets:
        key = (ticket.project_id, ticket.id)
        if key in folded:
            continue
        if key in children:
            parent = families[key].parent
            assert parent is not None
            # A sub-task shows in its task, or on its own when its task isn't listed.
            if (parent.project_id, parent.ticket_id) in emitted or not shown(ticket):
                continue
        elif key not in emitted:
            continue
        # One row per request: hand-offs whose receiving ticket another row shows are one task.
        target = receiver_of.get(key)
        if target is not None and not own_state(key):
            # A row with its own ask, approval or stuck flag is never dropped; a plain one is,
            # when another row of the same request is kept.
            if target in own_targets or target in claimed:
                continue
            claimed.add(target)
        rows.append(built[key])
    if category is not None:
        wanted = category_key(category)
        rows = [row for row in rows if category_key(row["category"] or "") == wanted]
    if source is not None:
        rows = [row for row in rows if (row.get("source") or {}).get("kind") == source]
    # Only for the rows shown: the worker reads cost a few queries per board.
    listed_keys = {(row["project_id"], row["id"]) for row in rows}
    for key in list(listed_keys):
        listed_keys.update(
            (sub_task.project.id, sub_task.ticket.id)
            for sub_task in sub_tasks.get(key, [])
            if sub_task.ticket is not None and sub_task.project is not None
        )
        target = receiver_of.get(key)
        if target is not None and target in folded:
            listed_keys.add(target)
    phases.mark("rows")
    workers_of = _task_workers(
        factory,
        [ticket for ticket in tickets if (ticket.project_id, ticket.id) in listed_keys],
        stages,
        user_id,
    )
    phases.mark("workers")
    for key, workers in workers_of.items():
        built[key]["running"] = workers.running
        built[key]["step"] = workers.step
        built[key]["worker_session_ids"] = workers.session_ids
        built[key]["prompted"] = workers.prompted
    staffed_elsewhere, prompted_elsewhere = _unlisted_reads(
        factory, sub_tasks, built, levels, user_id
    )
    # Once the workers and their prompts are read, so a prompt on a worker counts as waiting.
    for ticket in tickets:
        if (ticket.project_id, ticket.id) in built:
            row = built[(ticket.project_id, ticket.id)]
            row["spinning"] = _row_spins(
                row,
                ticket,
                projects[ticket.project_id][0],
                roles.get(ticket.project_id),
                own_started[(ticket.project_id, ticket.id)],
            )
    # After every row is final, so a sub-task reads as it would listed on its own.
    attached: set[tuple[str, str]] = set()
    # A receiver already shown as a sub-task of its own parent is never shown twice.
    listed_sub_task_refs = {
        (entry.ref.project_id, entry.ref.ticket_id)
        for row in rows
        for entry in sub_tasks.get((row["project_id"], row["id"]), [])
    }
    for row in rows:
        row["sub_tasks"] = _sub_task_rows(
            sub_tasks.get((row["project_id"], row["id"]), []),
            built,
            levels,
            user_id,
            now,
            settings,
            stages,
            roles,
            staffed_elsewhere,
            prompted_elsewhere,
        )
        # A task spins while any of its sub-tasks does, whichever board the sub-task is on;
        # a task waiting on a person or stuck doesn't spin, its sub-tasks notwithstanding.
        row["spinning"] = (
            row["state"] != "done"
            and not _row_waiting(row)
            and not row["stuck"]
            and (row["spinning"] or any(sub["spinning"] for sub in row["sub_tasks"]))
        )
        target = receiver_of.get((row["project_id"], row["id"]))
        if target is not None and target in folded and target not in attached:
            attached.add(target)
            receiver_row = {
                key: value for key, value in built[target].items() if key != "sub_tasks"
            }
            row["sub_tasks"].append(copy.deepcopy(receiver_row))
        elif (
            target is not None
            and target not in attached
            and target not in emitted
            and target not in children
            and target not in listed_sub_task_refs
            and not row["sub_tasks"]
        ):
            # The receiving agent's ticket is the work the hand-off waits on, so a row with no
            # sub-tasks of its own shows it as its one, even when it isn't the viewer's to list.
            attached.add(target)
            row["sub_tasks"] = _receiver_sub_task(
                receivers[(row["project_id"], row["id"])],
                hand_off_waits.get((row["project_id"], row["id"])),
                visible_by_id,
                built,
                levels,
                user_id,
                now,
                settings,
                stages,
                roles,
            )
    phases.mark("sub_tasks")
    listed = [
        (project, level)
        for project, level in projects.values()
        if project.id not in via and project.id != linked_board
    ]
    return {
        "object": "list",
        "data": rows,
        "projects": sorted(
            (
                {"id": project.id, "name": project.name, "can_file": level >= LEVEL_EDIT}
                for project, level in listed
            ),
            key=lambda entry: (entry["name"].casefold(), entry["id"]),
        ),
        # Which of those boards are agents', the built-in Omni first.
        "agents": sorted(
            (
                _agent_entry(project, level, block)
                for project, level in listed
                if (block := agent_block(project.config)) is not None
            ),
            key=lambda entry: (entry["builtin"] != "omni", entry["name"].casefold(), entry["id"]),
        ),
        "truncated": truncated,
        "recovery_asks": recovery_asks,
    }


def create_global_tasks_router(access: FactoryAccess) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    @router.get("/factory/tasks")
    async def get_tasks(
        request: Request,
        response: Response,
        show: Literal["mine", "all"] = "mine",
        done_days: int = Query(default=7, ge=0, le=365),
        project: str | None = Query(default=None, min_length=1, max_length=64),
        task_filter: Annotated[AgentTaskFilter | None, Query(alias="filter")] = None,
        category: str | None = Query(default=None, min_length=1, max_length=CATEGORY_MAX_CHARS),
        source: str | None = Query(default=None, min_length=1, max_length=64),
    ) -> dict[str, Any]:
        """Tickets across every Factory project the caller can see, for the Tasks page."""
        user_id = require_user(request, access.auth_provider)
        factory = available_factory(request)

        def read() -> tuple[dict[str, Any], str]:
            with counting_statements() as statements:
                phases = ListPhases(statements)
                listed = list_tasks(
                    factory,
                    user_id,
                    show=show,
                    done_days=done_days,
                    project_id=project,
                    agent_filter=task_filter,
                    category=category,
                    source=source,
                    phases=phases,
                )
                return listed, phases.header()

        listed, timing = await LIST_READS.run(read)
        response.headers["Server-Timing"] = timing
        return listed

    return router
