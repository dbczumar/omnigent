"""Keep each task's brief and close it once its sub-tasks are done.

A task on an agent's board is a ticket whose ordered children are its sub-tasks
(:mod:`omnigent.factory.sub_tasks`). After a write to a task or one of its
sub-tasks, :class:`TaskBriefs` reads the task again:

- When its last sub-task is done, it moves the task to Done.
- Otherwise, when what the brief says changed (the state, the count done, or which
  question is open), it posts one activity line with the new brief, which becomes the
  task's latest update. A periodic catch-up reads open tasks again for writes nothing
  heard, and writes only where the chat and the board disagree, so a quiet task stays quiet.
- A question the task or a sub-task raises, or one answered since, updates its card in the
  chat that recorded the task (:func:`~omnigent.omni_agents.progress_cards.sync_task_cards`).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import re
import uuid
from collections import OrderedDict
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.asks import ASK_EVENT, QUESTION, needs_human
from omnigent.factory.background import background_scope
from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL
from omnigent.factory.stages import DONE, Stages, project_stages
from omnigent.factory.stall import closing_labels
from omnigent.factory.sub_tasks import (
    SubTask,
    TaskProgress,
    brief,
    done_brief,
    done_stage,
    legacy_done_briefs,
    result_brief,
    task_ask,
    task_progress,
)
from omnigent.factory.system_actors import TASK_PROGRESS_AGENT_ID
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.progress_cards import (
    FiledChats,
    post_completion_card,
    recording_chat,
    sub_task_title,
    sync_task_cards,
    wake_saved,
)
from omnigent.planes.project_records import (
    EventActor,
    Ticket,
    TicketChange,
    TicketRef,
    factory_settings,
)

#: Change-of-plan turns remembered as told.
_DOERS_TOLD_MAX = 4096

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.background import OwnedProjects
    from omnigent.factory.runtime import FactoryRuntime, TicketActivityChange
    from omnigent.omni_agents.task_outcomes import DoerMemo
    from omnigent.planes.api import TurnDelivery
    from omnigent.planes.project_records import TicketEvent, TicketFamily

_logger = logging.getLogger(__name__)

SYSTEM_ACTOR_NAME = "task-progress"
#: The payload key whose value marks an event as this watcher's, holding what it said.
MARKER_KEY = "task_progress"
#: How far back a task's activity is read for the last brief.
_BRIEF_LOOKBACK = 50
#: How far back a closed task's activity is read for the close: nothing marks it while it
#: stays closed, however busy it gets.
_CLOSED_LOOKBACK_PAGES = 20
#: The marker key listing the sub-tasks it counted, so a sub-task added later is told
#: apart from one taken out and another put in.
_COUNTED_KEY = "counted"
#: The marker key listing the done sub-tasks whose result a brief gave or that finished
#: before results were given, so each finished sub-task's result reaches the task once.
_REPORTED_KEY = "reported"
#: The marker key listing the done sub-tasks the chat that recorded the task was told of,
#: so a wake that wasn't taken is sent again; a marker without it was told of its reported.
_WOKEN_KEY = "woken"
#: The close marker key holding the update it set, so a later brief knows it's its own.
_SAID_KEY = "said"
#: Where a sentence may end: a stop, then a word that starts a new one.
_SENTENCE_END = re.compile(r"[.!?]\s+(?=[\"“(]?[A-Z0-9])")
#: Words whose stop doesn't end a sentence.
_ABBREVIATIONS = frozenset(
    {"e.g.", "i.e.", "etc.", "vs.", "cf.", "approx.", "no.", "fig.", "mr.", "mrs.", "ms.", "dr."}
)
#: Initials and dotted abbreviations such as "U.S.".
_DOTTED = re.compile(r"^(?:[A-Za-z]\.)+$")
#: A sentence that only greets the person by name, such as "Thanks, Sam!": it says nothing
#: about what was delivered, so a take skips it.
_GREETING_SENTENCE = re.compile(r"^[A-Z][a-z]+,\s+[A-Z][\w'’-]*[.!?]$")
#: A line that only titles what follows: a markdown heading, or bold words alone.
_HEADING_LINE = re.compile(r"^\s*(?:#{1,6}\s+.*|\*\*[^*]+\*\*:?|__[^_]+__:?)\s*$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
#: The longest result one finished sub-task gives its task.
_RESULT_CHARS = 300
#: The longest update a done task's sub-tasks' results make.
_DELIVERED_CHARS = 500
#: Seconds between catch-up passes, and before the first one after a start.
CATCH_UP_SECONDS = 120.0
_CATCH_UP_FIRST_SECONDS = 15.0
#: What one catch-up pass reads, so it stays bounded: project keys (one indexed read a page),
#: and owned agent boards, one page of open tickets each from where the last pass left it.
_CATCH_UP_KEYS = 200
_CATCH_UP_BOARDS = 10
_PROJECT_KEYS_PAGE = 20
#: Boards whose ticket cursor a catch-up keeps, oldest dropped first (it then starts over).
_CATCH_UP_CURSORS_MAX = 1000
#: Event kinds that never change a task's progress, so they don't trigger a read.
_QUIET_KINDS = frozenset({"execution", "output"})
#: A ticket an ask cites, by its board number.
# A bare T-n; "OAB T-12" names another board's ticket.
_CITED_TICKET = re.compile(r"(?<![A-Z]{2} )\bT-(\d+)\b")


def _last_brief(
    factory: FactoryRuntime, task: Ticket, *, pages: int = 1
) -> tuple[dict[str, Any] | None, int, frozenset[str]]:
    """The marker of the task's newest brief or close, its position and what it may have
    said, if it's recent."""
    cursor: str | None = None
    for _ in range(pages):
        page = factory.tickets.list_events(
            task.project_id, task.id, after=cursor, limit=_BRIEF_LOOKBACK, newest_first=True
        )
        for event in page.items:
            payload = event.payload if isinstance(event.payload, dict) else {}
            marker = payload.get(MARKER_KEY)
            if isinstance(marker, dict):
                return marker, event.position, _said(payload, marker)
        cursor = page.next_cursor
        if cursor is None:
            break
    return None, -1, frozenset()


def _asking_at(factory: FactoryRuntime, child: Ticket, when: int) -> bool:
    """Whether *child* had an open ask at *when*, so a parent question raised then relayed
    it and the child's answer settles both."""
    asked: TicketEvent | None = None
    cursor: str | None = None
    for _ in range(_CLOSED_LOOKBACK_PAGES):
        page = factory.tickets.list_events_of_kind(
            child.project_id, child.id, ASK_EVENT, after=cursor, limit=_BRIEF_LOOKBACK
        )
        # Newest first (list_events_of_kind's order), so this is the latest ask by *when*.
        asked = next((event for event in page.items if event.created_at <= when), None)
        cursor = page.next_cursor
        if asked is not None or cursor is None:
            break
    if asked is None:
        return False
    cursor = None
    for _ in range(_CLOSED_LOOKBACK_PAGES):
        page = factory.tickets.list_events(
            child.project_id,
            child.id,
            after=cursor,
            since_position=asked.position,
            limit=_BRIEF_LOOKBACK,
        )
        for event in page.items:
            if event.created_at > when:
                return True
            if clears_ask(event.payload if isinstance(event.payload, dict) else {}):
                return False
        cursor = page.next_cursor
        if cursor is None:
            return True
    return False


def _settles_ask(payload: Any) -> bool:
    # A merge clears its ask in an execution event, which nothing else in it makes news.
    return isinstance(payload, dict) and (
        payload.get("cleared_by") is not None or bool(payload.get("cleared_needs_human"))
    )


def clears_ask(payload: dict[str, Any]) -> bool:
    if payload.get("cleared_by") is not None or payload.get("cleared_needs_human"):
        return True
    changes = payload.get("changes")
    labels = changes.get("labels") if isinstance(changes, dict) else None
    return isinstance(labels, list) and needs_human(labels) is None


def _said(payload: dict[str, Any], marker: dict[str, Any]) -> frozenset[str]:
    """What the brief *marker* belongs to set the task's update to."""
    text = payload.get("text")
    if isinstance(text, str):
        return frozenset({text})
    done, total = marker.get("done"), marker.get("total")
    if marker.get("closed") and isinstance(done, int) and isinstance(total, int):
        # A close keeps its counts, and what it said when that wasn't a count; closes
        # before the counts read right said "all".
        said = {
            *([marker[_SAID_KEY]] if isinstance(marker.get(_SAID_KEY), str) else []),
            done_brief(done, total),
            f"Done: all {total} sub-tasks finished.",
            f"Done: all {total} milestones finished.",
        }
        return frozenset(said) | legacy_done_briefs(done, total) | legacy_done_briefs(total, total)
    return frozenset()


def _counted(sub_tasks: list[SubTask]) -> list[str]:
    return sorted(sub_task.ref.ticket_id for sub_task in sub_tasks if sub_task.counted)


def _sub_task_added(last: dict[str, Any], derived: TaskProgress, sub_tasks: list[SubTask]) -> bool:
    """Whether an open sub-task counts now that didn't when *last* was written."""
    if derived.done == derived.total:
        return False
    counted = last.get(_COUNTED_KEY)
    if isinstance(counted, list):
        return any(
            sub_task.counted
            and sub_task.status != "done"
            and sub_task.ref.ticket_id not in counted
            for sub_task in sub_tasks
        )
    # Written before markers listed their sub-tasks.
    total = last.get("total")
    return isinstance(total, int) and derived.total > total


def _woken(marker: dict[str, Any], sub_tasks: list[SubTask]) -> set[str]:
    """The done sub-tasks *marker* says the task's chat was told of."""
    woken = marker.get(_WOKEN_KEY)
    if isinstance(woken, list):
        return {str(value) for value in woken}
    # Written before wakes were tracked: what it had reported was all there was to tell, so
    # an old task doesn't wake its chat with every part it ever finished.
    return _reported(marker, sub_tasks)


def _last_brief_event(factory: FactoryRuntime, task: Ticket) -> TicketEvent | None:
    """The task's newest brief or close event, for a copy that adds to its marker."""
    page = factory.tickets.list_events(
        task.project_id, task.id, limit=_BRIEF_LOOKBACK, newest_first=True
    )
    for event in page.items:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if isinstance(payload.get(MARKER_KEY), dict):
            return event
    return None


def _done_ids(sub_tasks: list[SubTask]) -> list[str]:
    return sorted(sub_task.ref.ticket_id for sub_task in sub_tasks if sub_task.status == "done")


def _reported(last: dict[str, Any] | None, sub_tasks: list[SubTask]) -> set[str]:
    """The done sub-tasks whose result a brief already gave, or that finished before
    results were given.

    One reopened since is no longer done, so its next finish is reported again. One that
    finished before its final update was written isn't here until it has one.
    """
    done = [sub_task for sub_task in sub_tasks if sub_task.status == "done"]
    ids = {sub_task.ref.ticket_id for sub_task in done}
    if last is None:
        return set()
    reported = last.get(_REPORTED_KEY)
    if isinstance(reported, list):
        return ids & set(reported)
    # Written before markers listed them: a higher count means the latest one finished.
    # Within a second, the later one in order, as sub-tasks run in order.
    if not isinstance(last.get("done"), int) or len(done) <= last["done"]:
        return ids
    latest = max(
        enumerate(done), key=lambda at: (at[1].ticket.updated_at if at[1].ticket else 0, at[0])
    )[1]
    return ids - {latest.ref.ticket_id}


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip(" .,;:") + "…"


def _first_sentence(text: str, *, keep_code: bool = False) -> str:
    """The first sentence of a final update, past any heading, on one line.

    With *keep_code*, inline code keeps its backticks, for a card's take to link it.
    """
    from omnigent.omni_agents.task_outcomes import _DONE_PREFIX, _flat

    lines = text.strip().splitlines()
    while len(lines) > 1 and (not lines[0].strip() or _HEADING_LINE.match(lines[0])):
        lines.pop(0)
    # Its first paragraph, or its first item when it opens with a list.
    first: list[str] = []
    for line in lines:
        if not line.strip() or (first and _LIST_ITEM.match(line)):
            break
        first.append(line)
        if _LIST_ITEM.match(line):
            break
    flat = _DONE_PREFIX.sub("", _flat("\n".join(first), keep_code=keep_code))
    stops: list[int] = []
    for end in _SENTENCE_END.finditer(flat):
        head = flat[: end.start() + 1]
        # A stop inside a code span is part of the file or command it names.
        if head.count("`") % 2:
            continue
        word = head.rsplit(None, 1)[-1].lstrip('("“')
        if word.lower() not in _ABBREVIATIONS and not _DOTTED.match(word):
            stops.append(end.start() + 1)
    if stops:
        flat = _delivering_sentence(flat, stops)
    return _clip(flat.rstrip(" ."), _RESULT_CHARS)


def _delivering_sentence(flat: str, stops: list[int]) -> str:
    """The first sentence of *flat* that isn't a greeting to the person, else its first one."""
    begin = 0
    # The text after the last stop is a sentence too.
    for stop in [*stops, len(flat)]:
        if flat[begin:stop].strip() and not _GREETING_SENTENCE.match(flat[begin:stop].strip()):
            return flat[begin:stop].lstrip()
        begin = stop
    return flat[: stops[0]]


def _visible(sub_task: SubTask) -> bool:
    """Whether everyone reading the task may read what *sub_task* says."""
    return sub_task.ticket is not None and sub_task.editable and not sub_task.hidden


def _final_result(
    factory: FactoryRuntime, project: Project, sub_task: SubTask, *, keep_code: bool = False
) -> str:
    """The first sentence of the sub-task's own final update, which says what it delivered."""
    from omnigent.omni_agents.task_outcomes import final_update_text

    if not _visible(sub_task):
        return ""
    assert sub_task.ticket is not None
    text = final_update_text(factory, sub_task.project or project, sub_task.ticket)
    return _first_sentence(text, keep_code=keep_code) if text else ""


def results(
    factory: FactoryRuntime,
    project: Project,
    unreported: list[SubTask],
    *,
    keep_code: bool = False,
) -> tuple[str, list[str]]:
    """What the *unreported* sub-tasks' final updates say, and which of them have one."""
    parts: list[str] = []
    said: list[str] = []
    for sub_task in unreported:
        if part := _final_result(factory, project, sub_task, keep_code=keep_code):
            parts.append(part)
            said.append(sub_task.ref.ticket_id)
    return "; ".join(parts), said


def delivered_sentences(
    factory: FactoryRuntime, finished: list[tuple[Project, Ticket]], *, keep_code: bool = False
) -> str:
    """Each finished part's first sentence, joined: what the parts delivered, for a card's take."""
    from omnigent.omni_agents.task_outcomes import final_update_text

    parts: list[str] = []
    for project, ticket in finished:
        text = final_update_text(factory, project, ticket)
        if text and (part := _first_sentence(text, keep_code=keep_code)):
            parts.append(part)
    return "; ".join(parts)


def _delivered(factory: FactoryRuntime, project: Project, sub_tasks: list[SubTask]) -> str:
    """What the task's finished sub-tasks delivered, from those its readers may see."""
    from omnigent.omni_agents.task_outcomes import delivered_text

    finished = [
        (sub_task.project or project, sub_task.ticket)
        for sub_task in sub_tasks
        if _visible(sub_task) and sub_task.status == "done" and sub_task.ticket is not None
    ]
    return _clip(delivered_text(factory, finished), _DELIVERED_CHARS)


class TaskBriefs:
    """Reconcile a task's brief and Done with its sub-tasks after each write."""

    def __init__(
        self,
        factory: FactoryRuntime,
        delivery: TurnDelivery | None = None,
        *,
        owned_projects: OwnedProjects | None = None,
    ) -> None:
        """*delivery* wakes the chat that recorded a task when a part of it finishes.

        :param owned_projects: Which projects this replica owns, so only one replica catches
            a board up; every project when omitted.
        """
        self._factory = factory
        self._delivery = delivery
        self._owned_projects = owned_projects
        self._catch_up: asyncio.Task[None] | None = None
        self._catch_up_after: tuple[int, str] | None = None
        self._catch_up_tickets: OrderedDict[tuple[int, str], str] = OrderedDict()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._filed = FiledChats()
        self._remove: Callable[[], None] | None = None
        self._stopped = False
        # Change-of-plan turns the chat is done with, newest last, so a refused one isn't
        # sent on every write; the chat's saved turn covers the rest after a restart.
        self._doers_told: OrderedDict[str, None] = OrderedDict()
        self._doer_memo: DoerMemo | None = None

    def start(self) -> None:
        """Listen for ticket writes and catch boards up now and then; call on the server's loop."""
        self._loop = asyncio.get_running_loop()
        self._remove = self._factory.on_ticket_events(self._heard)

        async def catch_up() -> None:
            await asyncio.sleep(_CATCH_UP_FIRST_SECONDS)
            while True:
                try:
                    await self.catch_up_once()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    _logger.warning("Task progress catch-up pass failed", exc_info=True)
                await asyncio.sleep(CATCH_UP_SECONDS)

        self._catch_up = self._loop.create_task(catch_up(), name="omni-task-progress-catch-up")

    async def stop(self) -> None:
        self._stopped = True
        if self._remove is not None:
            self._remove()
            self._remove = None
        if self._catch_up is not None:
            self._catch_up.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._catch_up
            self._catch_up = None
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _heard(self, change: TicketActivityChange) -> None:
        # On the writer's thread: hand the ticket to the loop and return at once.
        loop = self._loop
        if (
            self._stopped
            or loop is None
            or loop.is_closed()
            or not any(
                event.kind not in _QUIET_KINDS or _settles_ask(event.payload)
                for event in change.events
            )
        ):
            return
        loop.call_soon_threadsafe(
            self._schedule,
            change.workspace_id,
            change.project_id,
            change.ticket_id,
            context=contextvars.Context(),
        )

    def _schedule(self, workspace_id: int, project_id: str, ticket_id: str) -> None:
        if self._stopped:
            return
        task = asyncio.get_running_loop().create_task(
            self.heard(project_id, ticket_id, workspace_id=workspace_id),
            context=contextvars.Context(),
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def heard(
        self, project_id: str, ticket_id: str, *, workspace_id: int | None = None
    ) -> None:
        """Reconcile the written ticket if it's a task, and its parent task if it has one."""
        workspace = workspace_id if workspace_id is not None else current_workspace_id()
        try:
            with background_scope(workspace):
                family = await asyncio.to_thread(
                    self._factory.tickets.get_family, project_id, ticket_id
                )
            if family is None:
                return
            targets = []
            if family.children:
                targets.append(TicketRef(project_id, ticket_id))
            if family.parent is not None:
                targets.append(family.parent)
            for target in targets:
                await self.reconcile(target.project_id, target.ticket_id, workspace_id=workspace)
            # The written ticket and its parent: a re-assigned task, or a new sub-task.
            tasks: list[tuple[TicketRef, TicketFamily | None]] = [
                (TicketRef(project_id, ticket_id), family)
            ]
            if family.parent is not None:
                tasks.append((family.parent, None))
            await self._tell_doer_changes(tasks, workspace)
            await self._tell_finished_again(project_id, ticket_id, workspace)
            # A question on the task, or on one of its sub-tasks, is the task's to show.
            asking = family.parent or TicketRef(project_id, ticket_id)
            await self.sync_cards(asking.project_id, asking.ticket_id, workspace_id=workspace)
        except asyncio.CancelledError:
            raise
        except Exception:
            _logger.warning("Task progress for %s/%s failed", project_id, ticket_id, exc_info=True)

    async def catch_up_once(self) -> int:
        """One bounded pass over owned agent boards after the saved cursor: each open task a
        chat recorded is read again, as a write to it would be; returns the tasks read.

        A write is heard only by the process that made it, while it runs, so one made just
        before a restart, or whose read failed, would leave the task's brief and its chat's
        cards behind until the next write. What each read writes comes from the board and
        what the chat already holds, so a task already in line gets nothing new. A pass reads
        a page of each board's open tickets, so a board with more open work is read over
        several passes; finished tasks and tasks a chat filed for itself aren't read again.
        """
        if self._stopped or not self._factory.background_enabled():
            return 0
        tickets = self._factory.tickets
        read = 0
        keys_seen = 0
        boards = 0
        while keys_seen < _CATCH_UP_KEYS and boards < _CATCH_UP_BOARDS:
            # One more than a page, so the last page is known as the last.
            keys = await asyncio.to_thread(
                tickets.scan_project_keys, self._catch_up_after, _PROJECT_KEYS_PAGE + 1
            )
            batch = keys[:_PROJECT_KEYS_PAGE]
            owned = (
                set(await self._owned_projects([project_id for _, project_id in batch]))
                if self._owned_projects is not None
                else None
            )
            for workspace, project_id in batch:
                if self._stopped or not self._factory.background_enabled():
                    return read
                if boards >= _CATCH_UP_BOARDS:
                    return read
                self._catch_up_after = (workspace, project_id)
                keys_seen += 1
                if owned is not None and project_id not in owned:
                    continue
                try:
                    found = await self._catch_up_project(workspace, project_id)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    _logger.warning("Task progress catch-up skipped a project", exc_info=True)
                    continue
                if found is not None:
                    boards += 1
                    read += found
            if len(keys) <= _PROJECT_KEYS_PAGE:
                self._catch_up_after = None
                return read
        return read

    async def _catch_up_project(self, workspace: int, project_id: str) -> int | None:
        """Read one page of an active agent board's open chat-recorded tasks again; the tasks
        read, or ``None`` when it isn't such a board."""
        key = (workspace, project_id)
        with background_scope(workspace):
            project = await asyncio.to_thread(self._active_agent_board, project_id)
            if project is None:
                self._catch_up_tickets.pop(key, None)
                return None
            open_stages = [
                stage.id
                for stage in project_stages(factory_settings(project.config)).stages
                if not stage.is_complete
            ]
            if not open_stages:
                return None
            page = await asyncio.to_thread(
                self._factory.tickets.scan_ticket_page,
                project_id,
                open_stages,
                after=self._catch_up_tickets.pop(key, None),
            )
        if page.next_cursor is not None:
            self._catch_up_tickets[key] = page.next_cursor
            while len(self._catch_up_tickets) > _CATCH_UP_CURSORS_MAX:
                self._catch_up_tickets.popitem(last=False)
        recorded = [ticket.id for ticket in page.items if recording_chat(ticket)]
        for ticket_id in recorded:
            try:
                await self.reconcile(project_id, ticket_id, workspace_id=workspace)
                await self.sync_cards(project_id, ticket_id, workspace_id=workspace)
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.warning(
                    "Task progress catch-up for %s/%s failed", project_id, ticket_id, exc_info=True
                )
        return len(recorded)

    def _active_agent_board(self, project_id: str) -> Project | None:
        project = self._factory.project(project_id, refresh_gate=False)
        if project is None or agent_block(project.config) is None:
            return None
        return project if self._factory.project_active(project) else None

    async def _tell_doer_changes(
        self, tasks: list[tuple[TicketRef, TicketFamily | None]], workspace: int
    ) -> None:
        """Tell the chat that recorded each of *tasks* when another agent does it now."""
        from omnigent.omni_agents.task_outcomes import DoerMemo, post_doer_changes

        if self._doer_memo is None:
            self._doer_memo = DoerMemo()

        for task, family in tasks:
            with background_scope(workspace):
                wakes = await asyncio.to_thread(
                    post_doer_changes,
                    self._factory,
                    task.project_id,
                    task.ticket_id,
                    workspace,
                    family,
                    self._doer_memo,
                )
                for chat_id, request in wakes:
                    # Done with stays done: one refused for good isn't sent on every write.
                    if request.stable_id not in self._doers_told and await self._wake(
                        chat_id, request
                    ):
                        self._doers_told[request.stable_id] = None
                        while len(self._doers_told) > _DOERS_TOLD_MAX:
                            self._doers_told.popitem(last=False)

    async def _tell_finished_again(self, project_id: str, ticket_id: str, workspace: int) -> None:
        """Tell the chat that asked for *ticket_id* when it finishes again after a reopen."""
        from omnigent.omni_agents.task_outcomes import finish_wakes

        with background_scope(workspace):
            wakes = await asyncio.to_thread(
                finish_wakes, self._factory, project_id, ticket_id, workspace
            )
        for chat_id, request in wakes:
            if request.stable_id not in self._doers_told and await self._wake(chat_id, request):
                self._doers_told[request.stable_id] = None
                while len(self._doers_told) > _DOERS_TOLD_MAX:
                    self._doers_told.popitem(last=False)

    async def reconcile(
        self, project_id: str, ticket_id: str, *, workspace_id: int | None = None
    ) -> str | None:
        """Bring one task's brief and stage in line with its sub-tasks.

        :returns: ``"closed"``, ``"reopened"``, ``"brief"`` or ``None`` when nothing was
            written.
        """
        key = (project_id, ticket_id)
        lock = self._locks.setdefault(key, asyncio.Lock())
        workspace = workspace_id if workspace_id is not None else current_workspace_id()
        wakes: list[tuple[str, Any, list[str]]] = []
        try:
            async with lock:
                with background_scope(workspace):
                    done = await asyncio.to_thread(self._reconcile, project_id, ticket_id, wakes)
                    # Under the lock, so the next read sees what this one told the chat. A
                    # card written from the board (no request) is already what the chat hears.
                    for chat_id, request, ids in wakes:
                        if request is None or await self._wake(chat_id, request):
                            await asyncio.to_thread(self._mark_woken, project_id, ticket_id, ids)
            return done
        except asyncio.CancelledError:
            raise
        except Exception:
            _logger.warning("Task progress for %s/%s failed", project_id, ticket_id, exc_info=True)
            return None
        finally:
            if not lock.locked() and self._locks.get(key) is lock:
                del self._locks[key]

    async def _wake(self, chat_id: str, request: Any) -> bool:
        """Tell the chat; whether it's done with: it took the turn, holds it for its host, or
        refused it for good.

        One not done with is sent again on the task's next write, not on a timer.
        """
        if self._delivery is None:
            return False
        try:
            started = await self._delivery.deliver(chat_id, request)
        except Exception:
            _logger.warning("Couldn't tell a chat that part of its task finished", exc_info=True)
            return False
        if started:
            return True
        if started is False:
            # Refused: the chat is gone, closed or archived, so a retry can't land. A turn
            # held while the agent is at its budget limit is sent again.
            from omnigent.omni_agents.budget import holds_delivery

            try:
                held = await asyncio.to_thread(
                    holds_delivery, self._factory, request.project_id, chat_id
                )
            except Exception:
                _logger.warning("Couldn't check the budget for %s", chat_id, exc_info=True)
                return False
            return not held
        # None: held for an away host, or nothing saved and the next read sends it again.
        return await asyncio.to_thread(wake_saved, self._factory, chat_id, request.stable_id)

    def _mark_woken(self, project_id: str, ticket_id: str, ids: list[str]) -> None:
        """Record that the chat was told *ids* finished, on a copy of the task's last brief."""
        factory = self._factory
        project = factory.project(project_id, refresh_gate=False)
        task = factory.tickets.get_ticket(project_id, ticket_id)
        if task is None or project is None:
            return
        event = _last_brief_event(factory, task)
        if event is None:
            return
        marker = dict(event.payload[MARKER_KEY])
        # *ids* is everything the chat was told, read with the sub-tasks.
        recorded = marker.get(_WOKEN_KEY)
        woken = sorted((set(recorded) if isinstance(recorded, list) else set()) | set(ids))
        if isinstance(recorded, list) and woken == sorted(recorded):
            return
        seed = f"{task.id}:{event.position}:woken:{','.join(woken)}"
        factory.tickets.append_event(
            project_id,
            task.id,
            kind="execution",
            # Only what a brief says: a reopen's stage change isn't made again.
            payload={
                **{
                    key: event.payload[key]
                    for key in ("text", "system_actor")
                    if key in event.payload
                },
                MARKER_KEY: {**marker, _WOKEN_KEY: woken},
            },
            actor=EventActor(user_id=project.user_id, agent_id=TASK_PROGRESS_AGENT_ID),
            event_id=uuid.uuid5(uuid.NAMESPACE_URL, f"omnigent:task-progress:{seed}").hex,
        )

    async def sync_cards(
        self, project_id: str, ticket_id: str, *, workspace_id: int | None = None
    ) -> int:
        """Bring the task's New and question cards in its chat in line with the board."""
        key = (project_id, ticket_id)
        lock = self._locks.setdefault(key, asyncio.Lock())
        workspace = workspace_id if workspace_id is not None else current_workspace_id()
        try:
            async with lock:
                with background_scope(workspace):
                    return await asyncio.to_thread(self._task_cards, project_id, ticket_id)
        finally:
            if not lock.locked() and self._locks.get(key) is lock:
                del self._locks[key]

    def _task_cards(self, project_id: str, ticket_id: str) -> int:
        factory = self._factory
        project = factory.project(project_id, refresh_gate=False)
        if project is None or agent_block(project.config) is None:
            return 0
        task = factory.tickets.get_ticket(project.id, ticket_id)
        return sync_task_cards(factory, project, task, self._filed) if task is not None else 0

    def _reconcile(
        self,
        project_id: str,
        ticket_id: str,
        wakes: list[tuple[str, Any, list[str]]] | None = None,
    ) -> str | None:
        factory = self._factory
        project = factory.project(project_id, refresh_gate=False)
        # Tasks live on agents' boards; elsewhere children are only ordered links.
        if (
            project is None
            or agent_block(project.config) is None
            or not factory.project_active(project)
        ):
            return None
        task = factory.tickets.get_ticket(project.id, ticket_id)
        stages = project_stages(factory_settings(project.config))
        current = stages.get(task.stage_id) if task is not None else None
        if task is None:
            return None
        actor = EventActor(user_id=project.user_id, agent_id=TASK_PROGRESS_AGENT_ID)
        if self._close_settled_ask(project, stages, task, actor):
            task = factory.tickets.get_ticket(project.id, ticket_id)
            if task is None:
                return None
        derived, sub_tasks = task_progress(factory, project, task)
        if derived is None:
            return None
        text = brief(derived)
        if derived.state == "done":
            # A count tells the person nothing; what the sub-tasks delivered does.
            text = _delivered(factory, project, sub_tasks) or text
        counted = _counted(sub_tasks)
        if current is not None and current.is_complete:
            # A done task an open sub-task was added to since it closed reopens: its state
            # follows its children. Progress on the sub-tasks it closed over, or a dropped
            # task, leaves it as it is.
            if current.outcome != DONE:
                return None
            last, _position, said_texts = _last_brief(factory, task, pages=_CLOSED_LOOKBACK_PAGES)
            if last is None:
                return None
            if _sub_task_added(last, derived, sub_tasks):
                reopened = self._reopen(
                    project,
                    stages,
                    task,
                    derived,
                    last,
                    text,
                    counted,
                    _done_ids(sub_tasks),
                    actor,
                )
                return "reopened" if reopened else None
            # Its brief follows its sub-tasks while the brief is still this watcher's; a
            # final update someone wrote since stands.
            if task.latest_update not in said_texts or task.latest_update == text:
                return None
            return (
                "brief"
                if self._rebrief_closed(
                    project, task, derived, last, said_texts, text, counted, sub_tasks, actor
                )
                else None
            )
        # Read as far back as a closed task's close, so restart and flag lines since the
        # last brief never hide it and the same brief isn't posted again.
        last, position, _said = _last_brief(factory, task, pages=_CLOSED_LOOKBACK_PAGES)
        if derived.closes:
            if (
                last is not None
                and last.get("closed")
                and (last.get("done"), last.get("total")) == (derived.done, derived.total)
            ):
                # Someone reopened the task this closed; it stays open until its
                # sub-tasks change.
                return None
            closed = self._close(
                project, stages, task, derived, text, counted, _done_ids(sub_tasks), actor
            )
            return "closed" if closed else None
        before = _reported(last, sub_tasks)
        unreported = [
            sub_task
            for sub_task in sub_tasks
            if sub_task.status == "done" and sub_task.ref.ticket_id not in before
        ]
        result, resulted = results(factory, project, unreported)
        if result:
            # The finished sub-task's own result, so the task never keeps saying what that
            # sub-task was still waiting on.
            text = _clip(result_brief(derived, result), _DELIVERED_CHARS)
        # One on a board the readers can't see has no result to wait for: it's reported now.
        unseen = {sub_task.ref.ticket_id for sub_task in unreported if not _visible(sub_task)}
        reported = sorted(before | set(resulted) | unseen)
        woken = _woken(last, sub_tasks) if last is not None else set()
        # The parts the chat hasn't been told finished: now reported, or a wake not taken.
        to_wake = {
            sub_task.ref.ticket_id: sub_task_title(sub_task)
            for sub_task in sub_tasks
            if sub_task.status == "done"
            and sub_task.ref.ticket_id in reported
            and sub_task.ref.ticket_id not in woken
        }

        def wake(_brief_text: str) -> None:
            # The card is the whole news: no turn starts, so the chat writes nothing else.
            # A write that fails raises, and the parts stay unmarked for the next read.
            if wakes is None or not to_wake:
                return
            chat_id = recording_chat(task)
            if chat_id is None:
                return
            # A card that couldn't be written leaves its parts for the next read.
            if not post_completion_card(factory, project, task, to_wake):
                return
            wakes.append(
                (chat_id, None, sorted((woken & set(_done_ids(sub_tasks))) | set(to_wake)))
            )

        marker = derived.marker()
        said = {
            key: value
            for key, value in (last or {}).items()
            if key not in (_COUNTED_KEY, _REPORTED_KEY, _WOKEN_KEY)
        }
        # Markers written before they listed their sub-tasks stand while their counts do.
        fresh = last is not None and last.get(_COUNTED_KEY, counted) == counted
        if (
            not result
            and set(reported) == before
            and ((fresh and said == marker) or (last is None and task.latest_update == text))
        ):
            wake(task.latest_update or text)
            return None
        seed = f"{task.id}:{position}:{json.dumps(marker, sort_keys=True)}:{','.join(reported)}"
        event = factory.tickets.append_event(
            project.id,
            task.id,
            kind="execution",
            payload={
                "text": text,
                "system_actor": SYSTEM_ACTOR_NAME,
                MARKER_KEY: {
                    **marker,
                    _COUNTED_KEY: counted,
                    _REPORTED_KEY: reported,
                    _WOKEN_KEY: sorted(woken & set(_done_ids(sub_tasks))),
                },
            },
            actor=actor,
            latest_update=text,
            event_id=uuid.uuid5(uuid.NAMESPACE_URL, f"omnigent:task-progress:{seed}").hex,
        )
        if event is None:
            return None
        factory.ticket_activity_hinted(project.id, (task.id,))
        wake(text)
        return "brief"

    def _rebrief_closed(
        self,
        project: Project,
        task: Ticket,
        derived: TaskProgress,
        last: dict[str, Any],
        said_texts: frozenset[str],
        text: str,
        counted: list[str],
        sub_tasks: list[SubTask],
        actor: EventActor,
    ) -> bool:
        # Carried over from the close, so a reopen still returns where it closed from, a
        # person's reopen still stands, and a sub-task it closed over isn't a new one.
        kept = {key: last[key] for key in ("closed", "from") if key in last}
        closed_over = last.get(_COUNTED_KEY)
        if isinstance(closed_over, list):
            counted = sorted(set(closed_over) | set(counted))
        payload = {
            "text": text,
            "system_actor": SYSTEM_ACTOR_NAME,
            MARKER_KEY: {
                **derived.marker(),
                **kept,
                _COUNTED_KEY: counted,
                _REPORTED_KEY: _done_ids(sub_tasks),
            },
        }

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            # Under the ticket's lock: an update someone wrote since this read stands.
            if locked.latest_update not in said_texts or locked.latest_update == text:
                return TicketChange()
            return TicketChange(events=(("execution", payload),), latest_update=text)

        written = self._factory.tickets.edit_ticket(project.id, task.id, actor=actor, edit=edit)
        if written is None or not written[1]:
            return False
        self._factory.ticket_events_written(written[0], written[1])
        return True

    def _close_settled_ask(
        self, project: Project, stages: Stages, task: Ticket, actor: EventActor
    ) -> bool:
        """Close the task's question about one sub-task once that sub-task is done.

        Only an agent's question that cites exactly one ticket, a sub-task on this board,
        raised before it was done, while that sub-task asks nothing itself: then the
        question describes work that has finished, and a later brief or Stuck flag would
        show it as open. Anything else waits for an answer.
        """
        from omnigent.factory.tickets import completed_at

        factory = self._factory
        ask = task_ask(factory, project, task)
        if ask is None or ask.reason != QUESTION or ask.asker is not None:
            return False
        cited = {int(number) for number in _CITED_TICKET.findall(ask.question or "")}
        if len(cited) != 1:
            return False
        family = factory.tickets.get_family(project.id, task.id)
        if family is None:
            return False
        refs = [ref.ticket_id for ref in family.children if ref.project_id == project.id]
        children = factory.tickets.get_tickets(project.id, refs) if refs else {}
        number = next(iter(cited))
        child = next((c for c in children.values() if c.number == number), None)
        stage = stages.get(child.stage_id) if child is not None else None
        if (
            child is None
            or stage is None
            or not stage.is_complete
            or stage.outcome != DONE
            or needs_human(child.labels) is not None
        ):
            return False
        finished = completed_at(factory, child, stages)
        if finished is None or ask.raised_at is None or ask.raised_at >= finished:
            return False
        if not _asking_at(factory, child, ask.raised_at):
            return False
        question = needs_human(task.labels)
        text = f"Closed the question: T-{number}, which it asked about, is done."

        def edit(_project: Any, locked: Ticket, latest: Any) -> TicketChange:
            # Under the ticket's lock: a question asked or answered since stands.
            if needs_human(locked.labels) != question:
                return TicketChange()
            if latest is None or latest.position != ask.position:
                return TicketChange()
            labels = [label for label in locked.labels if label.get("key") != NEEDS_HUMAN_LABEL]
            return TicketChange(
                labels=labels,
                latest_update=text,
                payload={"text": text, "system_actor": SYSTEM_ACTOR_NAME},
            )

        written = factory.tickets.edit_ticket(
            project.id, task.id, actor=actor, edit=edit, latest_kind=ASK_EVENT
        )
        if written is None or not written[1]:
            return False
        factory.ticket_events_written(written[0], written[1])
        _logger.info("Closed task %s's question about its done sub-task %s", task.id, child.id)
        return True

    def _close(
        self,
        project: Project,
        stages: Stages,
        task: Ticket,
        derived: TaskProgress,
        text: str,
        counted: list[str],
        reported: list[str],
        actor: EventActor,
    ) -> bool:
        done = done_stage(stages)
        if done is None:
            return False

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            # Under the ticket's lock: a task someone already closed stays as it is.
            current = stages.get(locked.stage_id)
            if current is not None and current.is_complete:
                return TicketChange()
            payload: dict[str, Any] = {
                "changes": {"stage_id": done.id},
                "stage": done.snapshot(),
                "system_actor": SYSTEM_ACTOR_NAME,
                MARKER_KEY: {
                    "state": "done",
                    "closed": True,
                    "done": derived.done,
                    "total": derived.total,
                    # Where a reopen returns the task.
                    "from": current.id if current is not None else None,
                    _COUNTED_KEY: counted,
                    # The close gives every finished sub-task's result.
                    _REPORTED_KEY: reported,
                    _SAID_KEY: text,
                },
            }
            if current is not None:
                payload["previous_stage"] = current.snapshot()
            # The dropped wait stays out of payload changes: the close line already says why.
            labels = closing_labels(locked.labels)
            return TicketChange(
                stage_id=done.id,
                labels=labels if labels != locked.labels else None,
                latest_update=text,
                payload=payload,
            )

        written = self._factory.tickets.edit_ticket(project.id, task.id, actor=actor, edit=edit)
        if written is None or not written[1]:
            return False
        self._factory.ticket_events_written(written[0], written[1])
        return True

    def _reopen(
        self,
        project: Project,
        stages: Stages,
        task: Ticket,
        derived: TaskProgress,
        last: dict[str, Any],
        text: str,
        counted: list[str],
        reported: list[str],
        actor: EventActor,
    ) -> bool:
        # Back to the stage the watcher closed it from, else the first active stage past
        # the initial one.
        source = last.get("from")
        target = stages.get(source) if isinstance(source, str) else None
        if target is None or target.is_complete:
            active = [stage for stage in stages.stages if not stage.is_complete]
            target = next((stage for stage in active if stage.id != stages.initial.id), None) or (
                active[0] if active else None
            )
        if target is None:
            return False

        def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
            # Under the ticket's lock: only the done task this read still reopens.
            current = stages.get(locked.stage_id)
            if current is None or not current.is_complete or current.outcome != DONE:
                return TicketChange()
            return TicketChange(
                stage_id=target.id,
                payload={
                    "changes": {"stage_id": target.id},
                    "stage": target.snapshot(),
                    "previous_stage": current.snapshot(),
                    "system_actor": SYSTEM_ACTOR_NAME,
                    MARKER_KEY: {
                        "state": "reopened",
                        "done": derived.done,
                        "total": derived.total,
                        _COUNTED_KEY: counted,
                        _REPORTED_KEY: reported,
                    },
                },
                latest_update=text,
            )

        written = self._factory.tickets.edit_ticket(project.id, task.id, actor=actor, edit=edit)
        if written is None or not written[1]:
            return False
        self._factory.ticket_events_written(written[0], written[1])
        return True
