"""Keep each task's brief and close it once its milestones are done.

A task on an agent's board is a ticket whose ordered children are its milestones
(:mod:`omnigent.factory.milestones`). After a write to a task or one of its
milestones, :class:`TaskBriefs` reads the task again:

- When its last milestone is done, it moves the task to Done.
- Otherwise, when what the brief says changed (the state, the count done, or which
  question is open), it posts one activity line with the new brief, which becomes the
  task's latest update. Nothing is written on a timer, so a quiet task stays quiet.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.background import background_scope
from omnigent.factory.milestones import (
    Milestone,
    TaskProgress,
    brief,
    done_brief,
    done_stage,
    legacy_done_briefs,
    task_progress,
)
from omnigent.factory.stages import DONE, Stages, project_stages
from omnigent.factory.system_actors import TASK_PROGRESS_AGENT_ID
from omnigent.omni_agents import agent_block
from omnigent.planes.project_records import (
    EventActor,
    Ticket,
    TicketChange,
    TicketRef,
    factory_settings,
)

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime, TicketActivityChange

_logger = logging.getLogger(__name__)

SYSTEM_ACTOR_NAME = "task-progress"
#: The payload key whose value marks an event as this watcher's, holding what it said.
MARKER_KEY = "task_progress"
#: How far back a task's activity is read for the last brief.
_BRIEF_LOOKBACK = 50
#: How far back a closed task's activity is read for the close: nothing marks it while it
#: stays closed, however busy it gets.
_CLOSED_LOOKBACK_PAGES = 20
#: The marker key listing the milestones it counted, so a milestone added later is told
#: apart from one taken out and another put in.
_COUNTED_KEY = "counted"
#: The close marker key holding the update it set, so a later brief knows it's its own.
_SAID_KEY = "said"
#: The longest update a done task's sub-tasks' results make.
_DELIVERED_CHARS = 500
#: Event kinds that never change a task's progress, so they don't trigger a read.
_QUIET_KINDS = frozenset({"execution", "output"})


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


def _counted(milestones: list[Milestone]) -> list[str]:
    return sorted(milestone.ref.ticket_id for milestone in milestones if milestone.counted)


def _milestone_added(
    last: dict[str, Any], derived: TaskProgress, milestones: list[Milestone]
) -> bool:
    """Whether an open milestone counts now that didn't when *last* was written."""
    if derived.done == derived.total:
        return False
    counted = last.get(_COUNTED_KEY)
    if isinstance(counted, list):
        return any(
            milestone.counted
            and milestone.status != "done"
            and milestone.ref.ticket_id not in counted
            for milestone in milestones
        )
    # Written before markers listed their milestones.
    total = last.get("total")
    return isinstance(total, int) and derived.total > total


def _delivered(factory: FactoryRuntime, project: Project, milestones: list[Milestone]) -> str:
    """What the task's finished sub-tasks delivered, from those its readers may see."""
    from omnigent.omni_agents.task_outcomes import delivered_text

    finished = [
        (milestone.project or project, milestone.ticket)
        for milestone in milestones
        if milestone.ticket is not None
        and milestone.status == "done"
        and milestone.editable
        and not milestone.hidden
    ]
    text = delivered_text(factory, finished)
    if len(text) <= _DELIVERED_CHARS:
        return text
    return text[: _DELIVERED_CHARS - 1].rstrip(" .,;:") + "…"


class TaskBriefs:
    """Reconcile a task's brief and Done with its milestones after each write."""

    def __init__(self, factory: FactoryRuntime) -> None:
        self._factory = factory
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._remove: Callable[[], None] | None = None
        self._stopped = False

    def start(self) -> None:
        """Listen for ticket writes; call on the server's loop."""
        self._loop = asyncio.get_running_loop()
        self._remove = self._factory.on_ticket_events(self._heard)

    async def stop(self) -> None:
        self._stopped = True
        if self._remove is not None:
            self._remove()
            self._remove = None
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
            or not any(event.kind not in _QUIET_KINDS for event in change.events)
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
        except asyncio.CancelledError:
            raise
        except Exception:
            _logger.warning("Task progress for %s/%s failed", project_id, ticket_id, exc_info=True)

    async def reconcile(
        self, project_id: str, ticket_id: str, *, workspace_id: int | None = None
    ) -> str | None:
        """Bring one task's brief and stage in line with its milestones.

        :returns: ``"closed"``, ``"reopened"``, ``"brief"`` or ``None`` when nothing was
            written.
        """
        key = (project_id, ticket_id)
        lock = self._locks.setdefault(key, asyncio.Lock())
        workspace = workspace_id if workspace_id is not None else current_workspace_id()
        try:
            async with lock:
                with background_scope(workspace):
                    return await asyncio.to_thread(self._reconcile, project_id, ticket_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            _logger.warning("Task progress for %s/%s failed", project_id, ticket_id, exc_info=True)
            return None
        finally:
            if not lock.locked() and self._locks.get(key) is lock:
                del self._locks[key]

    def _reconcile(self, project_id: str, ticket_id: str) -> str | None:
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
        derived, milestones = task_progress(factory, project, task)
        if derived is None:
            return None
        actor = EventActor(user_id=project.user_id, agent_id=TASK_PROGRESS_AGENT_ID)
        text = brief(derived)
        if derived.state == "done":
            # A count tells the person nothing; what the sub-tasks delivered does.
            text = _delivered(factory, project, milestones) or text
        counted = _counted(milestones)
        if current is not None and current.is_complete:
            # A done task an open milestone was added to since it closed reopens: its state
            # follows its children. Progress on the milestones it closed over, or a dropped
            # task, leaves it as it is.
            if current.outcome != DONE:
                return None
            last, _position, said_texts = _last_brief(factory, task, pages=_CLOSED_LOOKBACK_PAGES)
            if last is None:
                return None
            if _milestone_added(last, derived, milestones):
                reopened = self._reopen(project, stages, task, derived, last, text, counted, actor)
                return "reopened" if reopened else None
            # Its brief follows its milestones while the brief is still this watcher's; a
            # final update someone wrote since stands.
            if task.latest_update not in said_texts or task.latest_update == text:
                return None
            return (
                "brief"
                if self._rebrief_closed(
                    project, task, derived, last, said_texts, text, counted, actor
                )
                else None
            )
        last, position, _said = _last_brief(factory, task)
        if derived.closes:
            if (
                last is not None
                and last.get("closed")
                and (last.get("done"), last.get("total")) == (derived.done, derived.total)
            ):
                # Someone reopened the task this closed; it stays open until its
                # milestones change.
                return None
            closed = self._close(project, stages, task, derived, text, counted, actor)
            return "closed" if closed else None
        marker = derived.marker()
        said = {key: value for key, value in (last or {}).items() if key != _COUNTED_KEY}
        # Markers written before they listed their milestones stand while their counts do.
        fresh = last is not None and last.get(_COUNTED_KEY, counted) == counted
        if (fresh and said == marker) or (last is None and task.latest_update == text):
            return None
        seed = f"{task.id}:{position}:{json.dumps(marker, sort_keys=True)}"
        event = factory.tickets.append_event(
            project.id,
            task.id,
            kind="execution",
            payload={
                "text": text,
                "system_actor": SYSTEM_ACTOR_NAME,
                MARKER_KEY: {**marker, _COUNTED_KEY: counted},
            },
            actor=actor,
            latest_update=text,
            event_id=uuid.uuid5(uuid.NAMESPACE_URL, f"omnigent:task-progress:{seed}").hex,
        )
        if event is None:
            return None
        factory.ticket_activity_hinted(project.id, (task.id,))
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
        actor: EventActor,
    ) -> bool:
        # Carried over from the close, so a reopen still returns where it closed from, a
        # person's reopen still stands, and a milestone it closed over isn't a new one.
        kept = {key: last[key] for key in ("closed", "from") if key in last}
        closed_over = last.get(_COUNTED_KEY)
        if isinstance(closed_over, list):
            counted = sorted(set(closed_over) | set(counted))
        payload = {
            "text": text,
            "system_actor": SYSTEM_ACTOR_NAME,
            MARKER_KEY: {**derived.marker(), **kept, _COUNTED_KEY: counted},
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

    def _close(
        self,
        project: Project,
        stages: Stages,
        task: Ticket,
        derived: TaskProgress,
        text: str,
        counted: list[str],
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
                    _SAID_KEY: text,
                },
            }
            if current is not None:
                payload["previous_stage"] = current.snapshot()
            return TicketChange(stage_id=done.id, latest_update=text, payload=payload)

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
                    },
                },
                latest_update=text,
            )

        written = self._factory.tickets.edit_ticket(project.id, task.id, actor=actor, edit=edit)
        if written is None or not written[1]:
            return False
        self._factory.ticket_events_written(written[0], written[1])
        return True
