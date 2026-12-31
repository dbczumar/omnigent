"""Orchestration health: how agents' recorded tasks went, read back from what the server stores.

Each task an agent's chat recorded in the window is read once: its activity (the failure
watch's markers, Stuck flags and who raised them), its worker sessions, the chat that asked
for it, and for a hand-off the receiving agent's thread. :func:`summarize` then turns those
facts into the scorecard's numbers, so the arithmetic is tested apart from the reads.
"""

from __future__ import annotations

import asyncio
import logging
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Query, Request

from omnigent.db.utils import now_epoch
from omnigent.entities import Project
from omnigent.factory.access import FactoryAccess, available_factory
from omnigent.factory.runtime import FactoryRuntime
from omnigent.factory.stages import CANCELLED, project_stages
from omnigent.factory.ticket_workers import KICKOFF_ACTOR_NAME, WORKER_INVOLVEMENTS
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.failure_watch import (  # read-only: its markers and actor
    FAILURE_WATCH_AGENT_ID,
    MARKER_KEY,
    STUCK_LABEL,
    SYSTEM_ACTOR_NAME,
)
from omnigent.omni_agents.guidance import PEER_MESSAGE_PREFIX
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_STALL_SECONDS,
    HAND_OFF_THREAD_LABEL,
    OWN_WORK_NO_HOST_REASON,
    agent_wrote,
    hand_off_acknowledgement,
    hand_off_reply,
    is_role_unstarted_reason,
    message_text,
)
from omnigent.omni_agents.inline_jobs import (
    INLINE_JOB_GUARD_LABEL_KEY,
    INLINE_JOB_WRITE_LIMIT_S,
    OVERRIDDEN,
    REFUSED,
    guard_record,
)
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from omnigent.omni_agents.wakes import is_urgent_ticket
from omnigent.planes.project_records import Ticket, TicketEvent, factory_settings
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.server.routes._auth_helpers import require_user
from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: The longest window a caller may ask for.
WINDOW_HOURS_MAX = 7 * 24
#: Tasks read per call, newest first; a window with more reports ``truncated``.
TASKS_MAX = 100
#: How far before a task was recorded its chat's request may be.
REQUEST_LOOKBACK_SECONDS = 30 * 60
#: Sessions read per board for the long-turn guard's counts, in pages of this size.
_GUARD_SCAN_PAGE = 256
_GUARD_SCAN_PAGES = 8
#: A task with no worker and no progress this long after it was recorded never started.
NEVER_STARTED_SECONDS = HAND_OFF_STALL_SECONDS
_EVENTS_PAGE = 100
#: Pages of a task's activity read; a task with more reports its numbers as a floor.
_EVENT_PAGES = 5
_ITEMS_PAGE = 100
#: Pages of a chat's items read for its count in the window; more reports the count as a floor.
_CHAT_ITEM_PAGES = 10
_WORKER_ITEMS_READ = 20
_LAST_TASK_ERROR_CODE_LABEL_KEY = "omnigent.last_task_error_code"
_RUNNER_FAILED_TO_START = "runner_failed_to_start"
_FLAGGED_STUCK = "Flagged Stuck: "
#: The failure watch's markers for a Stuck flag or a stall, by what they say went wrong.
_FLAG_MARKERS = {
    "stuck": "stuck",
    "hand_off_stalled": "hand_off_not_started",
    "hand_off_still_stalled": "hand_off_not_started",
    "hand_off_failed": "hand_off_failed",
    "own_work_stalled": "stalled",
    "role_not_picked_up": "not_picked_up",
    "urgent_asked": "urgent_asked",
    "roll_up": "rolled_up",
}
#: Markers for the watch taking a task's stuck label off.
_CLEAR_MARKERS = frozenset(
    {
        "recovered",
        "own_work_started",
        "role_picked_up",
        "hand_off_started",
        "roll_up_cleared",
        "budget_paused",
        "board_back",
        "urgent_ask_withdrawn",
    }
)
#: Outcome lines that bring word back: the task finished one way or the other.
_WORD_BACK_OUTCOMES = frozenset({"done", "cancelled"})


@dataclass(frozen=True)
class Flag:
    """One time a task was flagged: what for, who caught it, and when."""

    kind: str
    caught_by: str
    at: int
    reason: str = ""


@dataclass
class TaskFacts:
    """What the server stored about one recorded task."""

    project_id: str
    ticket_id: str
    number: int | None
    recorded_at: int
    requested_at: int | None = None
    worker_at: int | None = None
    progress_at: int | None = None
    #: ``"done"``, ``"cancelled"``, or ``None`` while it's open.
    finished: str | None = None
    urgent: bool = False
    hand_off: bool = False
    acknowledged: bool = False
    flags: list[Flag] = field(default_factory=list)
    restarts: int = 0
    moves: int = 0
    runner_failed: bool = False
    chat_id: str | None = None
    #: Its done or cancelled line reached the chat that asked for it.
    word_back: bool = False
    #: More activity than was read: its flags, restarts and moves are at least these.
    events_floor: bool = False

    @property
    def clean(self) -> bool:
        """Done with nothing going wrong on the way: no flag, restart or move."""
        return self.finished == "done" and not self.flags and not self.restarts and not self.moves


@dataclass(frozen=True)
class ChatFacts:
    """A chat that recorded tasks in the window: its items then, and any prompt it's on."""

    chat_id: str
    items: int
    items_floor: bool = False
    pending_prompts: int = 0
    #: Tasks whose done or cancelled line the chat shows.
    outcome_tickets: frozenset[str] = frozenset()


def _label(ticket: Ticket, key: str) -> str | None:
    return next(
        (label.get("value") or None for label in ticket.labels if label.get("key") == key), None
    )


def _caught_by(event: TicketEvent) -> str:
    """Who raised a flag: the failure watch, the task-start path, an agent, or a person."""
    system = event.payload.get("system_actor")
    if system == SYSTEM_ACTOR_NAME or event.actor.agent_id == FAILURE_WATCH_AGENT_ID:
        return "failure_watch"
    if system == KICKOFF_ACTOR_NAME:
        return "task_start"
    return "agent" if event.actor.session_id is not None else "person"


def _reason_kind(reason: str) -> str:
    if reason.startswith(OWN_WORK_NO_HOST_REASON):
        return "no_host"
    if reason.startswith("Work on it hasn't started"):
        return "not_started"
    if is_role_unstarted_reason(reason):
        return "not_picked_up"
    if "hasn't started it after" in reason:
        return "hand_off_not_started"
    return "stuck"


def read_events(
    facts: TaskFacts, events: Sequence[TicketEvent], worker_sessions: set[str]
) -> None:
    """Fold a task's activity, oldest first, into *facts*: flags, restarts, moves, progress.

    A flag is a failure watch marker, a "Flagged Stuck" line (the watch's and the task-start
    path's edits record no label change), or an edit that adds the stuck label while it's off.
    A move writes a restart line too, so restarts count only those that weren't moves.
    """
    stuck = False
    for event in sorted(events, key=lambda event: event.position):
        payload = event.payload if isinstance(event.payload, dict) else {}
        marker = payload.get(MARKER_KEY)
        text = payload.get("text") if isinstance(payload.get("text"), str) else ""
        changes = payload.get("changes") if isinstance(payload.get("changes"), dict) else {}
        if event.actor.session_id in worker_sessions and event.kind in (
            "comment",
            "updated",
            "output",
        ):
            if facts.progress_at is None or event.created_at < facts.progress_at:
                facts.progress_at = event.created_at
        if isinstance(marker, dict):
            kind = marker.get("kind")
            if kind == "restart":
                facts.restarts += 1
            elif kind == "moved":
                facts.moves += 1
            elif kind in _FLAG_MARKERS:
                flag_kind = _FLAG_MARKERS[kind]
                if kind == "stuck":
                    # The restart limit's flag is a crash loop; one with a cause is an error a
                    # restart won't fix.
                    flag_kind = (
                        "crash_loop"
                        if "tries" in marker
                        else "lasting_failure"
                        if marker.get("cause")
                        else "stuck"
                    )
                facts.flags.append(Flag(flag_kind, "failure_watch", event.created_at, text))
                stuck = True
            elif kind in _CLEAR_MARKERS:
                stuck = False
            continue
        labels = changes.get("labels")
        if isinstance(labels, list):
            has_stuck = any(
                isinstance(label, dict) and label.get("key") == STUCK_LABEL for label in labels
            )
            if has_stuck and not stuck:
                reason = next(
                    (
                        label.get("value", "")
                        for label in labels
                        if label.get("key") == STUCK_LABEL
                    ),
                    "",
                )
                facts.flags.append(
                    Flag(_reason_kind(reason), _caught_by(event), event.created_at, reason)
                )
            stuck = has_stuck
        elif text.startswith(_FLAGGED_STUCK) and not stuck:
            reason = text[len(_FLAGGED_STUCK) :].rstrip(".")
            facts.flags.append(
                Flag(_reason_kind(reason), _caught_by(event), event.created_at, reason)
            )
            stuck = True
        elif text.startswith("A host took the task"):
            stuck = False
    facts.restarts = max(facts.restarts - facts.moves, 0)


def _timing(tasks: Iterable[TaskFacts], gap: Callable[[TaskFacts], int | None]) -> dict[str, Any]:
    """Count, median and worst of *gap* over *tasks*, naming the worst one so it can be traced."""
    present = sorted(
        ((value, task) for task in tasks if (value := gap(task)) is not None),
        key=lambda pair: pair[0],
    )
    worst = present[-1] if present else None
    return {
        "count": len(present),
        "median_s": statistics.median(value for value, _task in present) if present else None,
        "worst_s": worst[0] if worst else None,
        "worst_task": _ref(worst[1]) if worst else None,
    }


def _request_to_recorded(task: TaskFacts) -> int | None:
    return _since(task.requested_at, task.recorded_at)


def _recorded_to_worker(task: TaskFacts) -> int | None:
    return _since(task.recorded_at, task.worker_at)


def _recorded_to_progress(task: TaskFacts) -> int | None:
    return _since(task.recorded_at, task.progress_at)


def _since(start: int | None, end: int | None) -> int | None:
    return max(end - start, 0) if start is not None and end is not None else None


def _never_started(task: TaskFacts, now: int) -> bool:
    return (
        task.finished is None
        and task.worker_at is None
        and task.progress_at is None
        and now - task.recorded_at >= NEVER_STARTED_SECONDS
    )


def summarize(
    tasks: Sequence[TaskFacts],
    chats: Sequence[ChatFacts],
    *,
    now: int,
    blocked_workers: int = 0,
) -> dict[str, Any]:
    """The scorecard's numbers from the facts read for the window."""
    flags = [(task, flag) for task in tasks for flag in task.flags]
    caught: dict[str, dict[str, int]] = {}
    for _task, flag in flags:
        by = caught.setdefault(flag.kind, {})
        by[flag.caught_by] = by.get(flag.caught_by, 0) + 1
    never = [task for task in tasks if _never_started(task, now)]
    urgent = [task for task in tasks if task.urgent]
    hand_offs = [task for task in tasks if task.hand_off]
    task_count_by_chat: dict[str, int] = {}
    for task in tasks:
        if task.chat_id is not None:
            task_count_by_chat[task.chat_id] = task_count_by_chat.get(task.chat_id, 0) + 1
    per_chat = [
        {
            "chat_id": chat.chat_id,
            "tasks": task_count_by_chat.get(chat.chat_id, 0),
            "items": chat.items,
            "items_floor": chat.items_floor,
            "items_per_task": round(chat.items / task_count_by_chat[chat.chat_id], 1)
            if task_count_by_chat.get(chat.chat_id)
            else None,
        }
        for chat in chats
    ]
    chat_items = sum(chat.items for chat in chats)
    chat_tasks = sum(task_count_by_chat.get(chat.chat_id, 0) for chat in chats)
    return {
        "attempts": len(tasks),
        "finished": {
            "clean": sum(task.clean for task in tasks),
            "done": sum(task.finished == "done" for task in tasks),
            "cancelled": sum(task.finished == "cancelled" for task in tasks),
            "open": sum(task.finished is None for task in tasks),
        },
        "timings": {
            "request_to_recorded": _timing(tasks, _request_to_recorded),
            "recorded_to_worker": _timing(tasks, _recorded_to_worker),
            "recorded_to_progress": _timing(tasks, _recorded_to_progress),
        },
        "never_started": {"count": len(never), "tasks": [_ref(task) for task in never]},
        "flags": {
            "count": len(flags),
            "by_kind": caught,
            "tasks": [
                {**_ref(task), "kind": flag.kind, "caught_by": flag.caught_by, "at": flag.at}
                for task, flag in flags
            ],
        },
        "restarts": sum(task.restarts for task in tasks),
        "moves": sum(task.moves for task in tasks),
        "crash_loops": sum(flag.kind == "crash_loop" for _task, flag in flags),
        "runners_failed_to_start": sum(task.runner_failed for task in tasks),
        "blocked_on_prompt": {
            "chats": sum(chat.pending_prompts > 0 for chat in chats),
            "workers": blocked_workers,
        },
        "chat_items": {
            "items": chat_items,
            "tasks": chat_tasks,
            "per_task": round(chat_items / chat_tasks, 1) if chat_tasks else None,
            "chats": per_chat,
        },
        "urgent": {
            "count": len(urgent),
            "recorded_to_worker": _timing(urgent, _recorded_to_worker),
            "recorded_to_progress": _timing(urgent, _recorded_to_progress),
        },
        "hand_offs": {
            "sent": len(hand_offs),
            "started": sum(task.worker_at is not None for task in hand_offs),
            "acknowledged": sum(task.acknowledged for task in hand_offs),
            "word_back": sum(task.word_back for task in hand_offs),
        },
        "outcome_lines": sum(task.word_back for task in tasks),
        "events_floor": sum(task.events_floor for task in tasks),
    }


def _ref(task: TaskFacts) -> dict[str, Any]:
    return {"project_id": task.project_id, "ticket_id": task.ticket_id, "number": task.number}


def agent_boards(
    factory: FactoryRuntime, user_id: str | None, project_id: str | None
) -> list[Project]:
    """The agents' boards *user_id* manages, or just *project_id* when it's one of them."""
    if project_id is not None:
        visible = list(factory.visible_projects(user_id, [project_id]).values())
    else:
        visible = factory.task_projects(user_id)
    return [
        project
        for project, level in visible
        if level >= LEVEL_MANAGE and agent_block(project.config) is not None
    ]


def _recorded_tasks(
    factory: FactoryRuntime, project: Project, since: int, limit: int
) -> tuple[list[Ticket], bool]:
    """The board's tasks a chat recorded since *since*, newest first, and whether more were cut."""
    stage_ids = [stage.id for stage in project_stages(factory_settings(project.config)).stages]
    found: list[Ticket] = []
    after: str | None = None
    while True:
        page = factory.tickets.scan_ticket_page(project.id, stage_ids, after=after)
        for ticket in page.items:
            if ticket.created_at < since:
                return found, False
            if _label(ticket, HAND_OFF_CHAT_LABEL) is None:
                continue
            if len(found) >= limit:
                return found, True
            found.append(ticket)
        if page.next_cursor is None:
            return found, False
        after = page.next_cursor


class _Chats:
    """Each chat's messages and item count, read once however many of its tasks ask."""

    def __init__(self, store: ConversationStore, since: int) -> None:
        self._store = store
        self._since = since
        self._requests: dict[str, list[tuple[int, bool]]] = {}

    def requested_at(self, chat_id: str, recorded_at: int, *, from_agent: bool) -> int | None:
        """The chat's latest request at or before *recorded_at*, within the lookback.

        A request is a person's message, or for a task another agent asked for, that agent's.
        """
        if chat_id not in self._requests:
            self._requests[chat_id] = self._user_message_times(chat_id)
        earlier = [
            at for at, peer in self._requests[chat_id] if at <= recorded_at and peer == from_agent
        ]
        latest = max(earlier, default=None)
        return (
            latest
            if latest is not None and recorded_at - latest <= REQUEST_LOOKBACK_SECONDS
            else None
        )

    def _user_message_times(self, chat_id: str) -> list[tuple[int, bool]]:
        """When each user-role message came, and whether another agent sent it."""
        times: list[tuple[int, bool]] = []
        try:
            for item in self._newest_items(chat_id, type="message"):
                if getattr(item.data, "role", None) == "user":
                    times.append(
                        (item.created_at, message_text(item).startswith(PEER_MESSAGE_PREFIX))
                    )
        except Exception:
            _logger.warning("Couldn't read chat %s", chat_id, exc_info=True)
        return times

    def _newest_items(self, chat_id: str, *, type: str | None = None) -> Iterable[Any]:
        """The chat's items newest first, back to the lookback before the window."""
        older_than: str | None = None
        for _ in range(_CHAT_ITEM_PAGES):
            page = self._store.list_items(
                chat_id, limit=_ITEMS_PAGE, after=older_than, order="desc", type=type
            )
            for item in page.data:
                if item.created_at < self._since - REQUEST_LOOKBACK_SECONDS:
                    return
                yield item
            if not page.data or not page.has_more:
                return
            older_than = page.data[-1].id

    def facts(self, chat_id: str) -> ChatFacts:
        count = 0
        floor = False
        outcomes: set[str] = set()
        try:
            seen = 0
            for item in self._newest_items(chat_id):
                seen += 1
                if item.created_at >= self._since:
                    count += 1
                if (
                    item.type == "resource_event"
                    and getattr(item.data, "event_type", None) == TASK_OUTCOME_EVENT_TYPE
                    and (getattr(item.data, "resource", None) or {}).get("outcome")
                    in _WORD_BACK_OUTCOMES
                ):
                    outcomes.add(item.data.resource_id)
            floor = seen >= _CHAT_ITEM_PAGES * _ITEMS_PAGE
        except Exception:
            _logger.warning("Couldn't count chat %s", chat_id, exc_info=True)
        pending = 0
        try:
            chat = self._store.get_conversation(chat_id, label_keys=())
            pending = (chat.pending_elicitation_count or 0) if chat is not None else 0
        except Exception:
            _logger.warning("Couldn't read chat %s", chat_id, exc_info=True)
        return ChatFacts(chat_id, count, floor, pending, frozenset(outcomes))


def _task_facts(
    factory: FactoryRuntime,
    store: ConversationStore,
    project: Project,
    ticket: Ticket,
    chats: _Chats,
) -> tuple[TaskFacts, int]:
    """One task's facts, and how many of its live workers wait on a prompt."""
    stages = project_stages(factory_settings(project.config))
    stage = stages.get(ticket.stage_id)
    chat_id = _label(ticket, HAND_OFF_CHAT_LABEL)
    thread_id = _label(ticket, HAND_OFF_THREAD_LABEL)
    facts = TaskFacts(
        project_id=project.id,
        ticket_id=ticket.id,
        number=ticket.number,
        recorded_at=ticket.created_at,
        finished=(
            (CANCELLED if stage.outcome == CANCELLED else "done")
            if stage is not None and stage.is_complete
            else None
        ),
        urgent=is_urgent_ticket(ticket.labels, ticket.priority),
        hand_off=thread_id is not None,
        chat_id=chat_id,
    )
    if chat_id is not None:
        facts.requested_at = chats.requested_at(
            chat_id, ticket.created_at, from_agent=_label(ticket, ASKED_BY_LABEL) is not None
        )
    links = factory.tickets.ticket_sessions(project.id, ticket.id, limit=50).items
    workers = sorted(
        (link for link in links if link.involvement in WORKER_INVOLVEMENTS),
        key=lambda link: link.created_at,
    )
    if workers:
        facts.worker_at = workers[0].created_at
    blocked = 0
    for link in workers:
        session = store.get_conversation(
            link.session_id, label_keys=(_LAST_TASK_ERROR_CODE_LABEL_KEY,)
        )
        if session is None:
            continue
        if session.labels.get(_LAST_TASK_ERROR_CODE_LABEL_KEY) == _RUNNER_FAILED_TO_START:
            facts.runner_failed = True
        if (session.pending_elicitation_count or 0) > 0 and not session.archived:
            blocked += 1
        try:
            items = store.list_items(link.session_id, limit=_WORKER_ITEMS_READ).data
        except Exception:
            _logger.warning("Couldn't read worker session %s", link.session_id, exc_info=True)
            continue
        wrote = next((item.created_at for item in items if agent_wrote(item)), None)
        if wrote is not None and (facts.progress_at is None or wrote < facts.progress_at):
            facts.progress_at = wrote
    if thread_id is not None:
        # The receiving agent's thread does the work: its first reply is the worker running.
        _readable, reply = hand_off_reply(store, ticket.id, thread_id)
        if reply is not None:
            facts.worker_at = min(reply.created_at, facts.worker_at or reply.created_at)
            facts.progress_at = min(reply.created_at, facts.progress_at or reply.created_at)
        if chat_id is not None:
            facts.acknowledged = (
                hand_off_acknowledgement(
                    store, chat_id, thread_id, ticket.id, ticket.created_at, ticket.number
                )
                is not None
            )
    events: list[TicketEvent] = []
    after: str | None = None
    for _ in range(_EVENT_PAGES):
        page = factory.tickets.list_events(project.id, ticket.id, after=after, limit=_EVENTS_PAGE)
        events.extend(page.items)
        after = page.next_cursor
        if after is None:
            break
    facts.events_floor = after is not None
    read_events(facts, events, {link.session_id for link in workers})
    return facts, blocked


def host_health(hosts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The hosts' side of the scorecard from each host's id, name, liveness, load and sessions."""
    return {
        "online": sum(bool(host["online"]) for host in hosts),
        "total": len(hosts),
        "hosts": [dict(host) for host in hosts],
    }


def _guard_counts(
    store: ConversationStore | None, boards: Sequence[Project], since: int
) -> dict[str, Any] | None:
    if store is None:
        return None
    try:
        return hand_off_guard(store, boards, since)
    except Exception:
        _logger.warning("Couldn't read the long-turn guard's counts", exc_info=True)
        return None


def orchestration_health(
    factory: FactoryRuntime,
    user_id: str | None,
    *,
    project_id: str | None,
    since: int,
    now: int,
    hosts: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """The scorecard's numbers for the tasks agents' chats recorded since *since*."""
    store = factory.conversation_store
    boards = agent_boards(factory, user_id, project_id)
    tasks: list[TaskFacts] = []
    blocked_workers = 0
    unreadable = 0
    truncated = False
    chats = _Chats(store, since) if store is not None else None
    for board in boards:
        left = TASKS_MAX - len(tasks)
        # With no room left, a board only says whether it had tasks that were cut.
        recorded, cut = _recorded_tasks(factory, board, since, left)
        truncated = truncated or cut
        if store is None or chats is None:
            continue
        for ticket in recorded:
            try:
                facts, blocked = _task_facts(factory, store, board, ticket, chats)
            except Exception:
                _logger.warning("Couldn't read task %s", ticket.id, exc_info=True)
                unreadable += 1
                continue
            tasks.append(facts)
            blocked_workers += blocked
    chat_ids = sorted({task.chat_id for task in tasks if task.chat_id is not None})
    chat_facts = [chats.facts(chat_id) for chat_id in chat_ids] if chats is not None else []
    outcomes = {chat.chat_id: chat.outcome_tickets for chat in chat_facts}
    for task in tasks:
        task.word_back = task.ticket_id in outcomes.get(task.chat_id or "", frozenset())
    return {
        "since": since,
        "now": now,
        "boards": [{"id": board.id, "name": board.name} for board in boards],
        "truncated": truncated,
        "unreadable": unreadable,
        **summarize(tasks, chat_facts, now=now, blocked_workers=blocked_workers),
        "hand_off_guard": _guard_counts(store, boards, since),
        "hosts": host_health(hosts),
    }


def hand_off_guard(
    store: ConversationStore, boards: Sequence[Project], since: int
) -> dict[str, Any]:
    """What the long-turn guard did since *since*, per session, from each session's own record.

    Counts are turns: a refused turn retrying its write is one trigger, and an override is a
    turn the person asked to keep in the chat. A session whose oldest kept turn is in the
    window may have had earlier ones there too, so it's marked a floor.
    """
    sessions: list[dict[str, Any]] = []
    truncated = False
    for board in boards:
        after: str | None = None
        for page in range(_GUARD_SCAN_PAGES):
            ids = store.list_project_conversation_ids_page(
                board.id, after=after, limit=_GUARD_SCAN_PAGE
            )
            if not ids:
                break
            batch = store.get_conversations(ids, label_keys=(INLINE_JOB_GUARD_LABEL_KEY,))
            for conversation_id in ids:
                conversation = batch.get(conversation_id)
                value = (
                    conversation.labels.get(INLINE_JOB_GUARD_LABEL_KEY) if conversation else None
                )
                if not value:
                    continue
                totals, turns = guard_record(value)
                # A turn is guarded only once it has run the limit, so one that started
                # up to that long before the window can have its outcome inside it.
                recent = [
                    codes for turn, codes in turns if turn + INLINE_JOB_WRITE_LIMIT_S >= since
                ]
                if not recent:
                    continue
                kept = sum(len(codes) for _turn, codes in turns)
                sessions.append(
                    {
                        "session_id": conversation_id,
                        "board_id": board.id,
                        "refused": sum("r" in codes for codes in recent),
                        "overridden": sum("o" in codes for codes in recent),
                        "floor": len(recent) == len(turns)
                        and kept < totals[REFUSED] + totals[OVERRIDDEN],
                    }
                )
            if len(ids) < _GUARD_SCAN_PAGE:
                break
            after = ids[-1]
            if page == _GUARD_SCAN_PAGES - 1:
                truncated = bool(
                    store.list_project_conversation_ids_page(board.id, after=after, limit=1)
                )
    return {
        "refused": sum(entry["refused"] for entry in sessions),
        "overridden": sum(entry["overridden"] for entry in sessions),
        "sessions": sessions,
        "truncated": truncated,
    }


def _hosts(
    request: Request, user_id: str | None, store: ConversationStore | None
) -> list[dict[str, Any]]:
    """The caller's own hosts: liveness as the hosts list reads it, load, and active sessions.

    These are the signed-in caller's hosts, not the agents' owners'.
    """
    from omnigent.server.routes._host_launch import resolve_host_liveness_window_s
    from omnigent.server.routes.hosts import host_load_view
    from omnigent.stores.host_store import host_is_live

    state = request.app.state
    host_store = getattr(state, "host_store", None)
    if host_store is None:
        return []
    owned = host_store.list_hosts(user_id if user_id is not None else "local")
    now = now_epoch()
    ttl_s = resolve_host_liveness_window_s(getattr(state, "host_liveness_ttl_s", None))
    registry = getattr(state, "host_registry", None)
    active: dict[str, int] = {}
    if store is not None:
        try:
            active = store.count_active_sessions_by_host([h.host_id for h in owned])
        except Exception:
            _logger.warning("Couldn't count sessions on hosts", exc_info=True)
    return [
        {
            "host_id": host.host_id,
            "name": host.name,
            "online": host_is_live(host, now, ttl_s),
            "load": host_load_view(registry, host.host_id, host) if registry is not None else None,
            "active_sessions": active.get(host.host_id, 0),
        }
        for host in owned
    ]


def create_orchestration_health_router(access: FactoryAccess) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    @router.get("/factory/orchestration-health")
    async def get_orchestration_health(
        request: Request,
        project: str | None = Query(default=None, min_length=1, max_length=64),
        hours: int = Query(default=24, ge=1, le=WINDOW_HOURS_MAX),
    ) -> dict[str, Any]:
        """The orchestration scorecard's numbers for the agents' boards the caller manages."""
        user_id = require_user(request, access.auth_provider)
        factory = available_factory(request)
        now = now_epoch()

        def read() -> dict[str, Any]:
            return orchestration_health(
                factory,
                user_id,
                project_id=project,
                since=now - hours * 3600,
                now=now,
                hosts=_hosts(request, user_id, factory.conversation_store),
            )

        return await asyncio.to_thread(read)

    return router
