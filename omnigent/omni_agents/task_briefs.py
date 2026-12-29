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
from omnigent.factory.milestones import TaskProgress, brief, done_stage, task_progress
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import Stages, project_stages
from omnigent.factory.ticket_store import EventActor, Ticket, TicketChange, TicketRef
from omnigent.omni_agents import agent_block

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime, TicketActivityChange

_logger = logging.getLogger(__name__)

SYSTEM_ACTOR_NAME = "task-progress"
TASK_PROGRESS_AGENT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "omnigent:omni-agents:task-progress").hex
#: The payload key whose value marks an event as this watcher's, holding what it said.
MARKER_KEY = "task_progress"
#: How far back a task's activity is read for the last brief.
_BRIEF_LOOKBACK = 50
#: Event kinds that never change a task's progress, so they don't trigger a read.
_QUIET_KINDS = frozenset({"execution", "output"})


def _last_brief(factory: FactoryRuntime, task: Ticket) -> tuple[dict[str, Any] | None, int]:
    """The marker of the task's newest brief or close, and its position, if it's recent."""
    page = factory.tickets.list_events(
        task.project_id, task.id, limit=_BRIEF_LOOKBACK, newest_first=True
    )
    for event in page.items:
        payload = event.payload if isinstance(event.payload, dict) else {}
        marker = payload.get(MARKER_KEY)
        if isinstance(marker, dict):
            return marker, event.position
    return None, -1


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

        :returns: ``"closed"``, ``"brief"`` or ``None`` when nothing was written.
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
        # A closed task keeps its last brief; the move that closed it says why.
        if task is None or (current is not None and current.is_complete):
            return None
        derived, _milestones = task_progress(factory, project, task)
        if derived is None:
            return None
        actor = EventActor(user_id=project.user_id, agent_id=TASK_PROGRESS_AGENT_ID)
        text = brief(derived)
        last, position = _last_brief(factory, task)
        if derived.closes:
            if (
                last is not None
                and last.get("closed")
                and (last.get("done"), last.get("total")) == (derived.done, derived.total)
            ):
                # Someone reopened the task this closed; it stays open until its
                # milestones change.
                return None
            return "closed" if self._close(project, stages, task, derived, text, actor) else None
        marker = derived.marker()
        if last == marker or (last is None and task.latest_update == text):
            return None
        seed = f"{task.id}:{position}:{json.dumps(marker, sort_keys=True)}"
        event = factory.tickets.append_event(
            project.id,
            task.id,
            kind="execution",
            payload={"text": text, "system_actor": SYSTEM_ACTOR_NAME, MARKER_KEY: marker},
            actor=actor,
            latest_update=text,
            event_id=uuid.uuid5(uuid.NAMESPACE_URL, f"omnigent:task-progress:{seed}").hex,
        )
        if event is None:
            return None
        factory.ticket_activity_hinted(project.id, (task.id,))
        return "brief"

    def _close(
        self,
        project: Project,
        stages: Stages,
        task: Ticket,
        derived: TaskProgress,
        text: str,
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
