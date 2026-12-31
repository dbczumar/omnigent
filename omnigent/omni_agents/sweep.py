"""The 15-minute sweep an agent's board gets once it watches anything.

Event automations only see the sources they name, so an agent whose owner set up a
Slack watch never hears about a review request on GitHub or an invite on their
calendar. The first time a run of one of the owner's automations on the board
finishes, the board gets the standard sweep of every connected source, once. A sweep the person
deletes stays deleted: the board's ``sweep_added_at`` mark is never cleared.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from typing import TYPE_CHECKING

from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY, agent_block
from omnigent.omni_agents.automations import (
    SWEEP_AUTOMATION_NAME,
    is_agent_project,
    is_deleted_agent,
    is_sweep,
)

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.entities.scheduled_task import ScheduledTask
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.project_store import ProjectStore
    from omnigent.stores.scheduled_task_store import ScheduledTaskStore

_logger = logging.getLogger(__name__)

SWEEP_ADDED_KEY = "sweep_added_at"
SWEEP_RRULE = "FREQ=MINUTELY;INTERVAL=15"
SWEEP_MAX_COST_USD = 1.0
SWEEP_PROMPT = (
    "Check my connected sources for work that is new since the last run and needs me, "
    'read-only. Each new item is its own task. With nothing new, say "Nothing new."'
)
SWEEP_NOTICE_TEXT = "Added a 15-minute check of your connected sources. Delete it anytime."
SWEEP_NOTICE_LABEL_PREFIX = "omni_agent.sweep_notice:"

#: Names each board's sweep by its project, so two fires at once make one sweep.
_SWEEP_ID_NAMESPACE = uuid.UUID("5d0c4f0e-3f0a-4b8e-9a51-0f7a2a9c6e11")


def sweep_task_id(project_id: str) -> str:
    """The id of the sweep added to *project_id*'s board."""
    return uuid.uuid5(_SWEEP_ID_NAMESPACE, project_id).hex


def ensure_sweep(
    *,
    task_store: ScheduledTaskStore,
    project_store: ProjectStore,
    conversation_store: ConversationStore,
    factory: FactoryRuntime | None,
    project: Project | None,
    task: ScheduledTask,
) -> ScheduledTask | None:
    """Add the board's sweep after a run of *task*, one of its owner's automations; once ever.

    Nothing is added for a board that has a sweep, had one added before, or isn't a live
    agent's, nor for a run that isn't the owner's own or whose automation is no longer
    active. The sweep runs where *task* runs, with every connection there, and checks only
    sources already connected.

    :returns: The sweep it added, or ``None``.
    """
    from omnigent.server.routes.scheduled_task_permissions import scheduled_task_owner_id

    if project is None or not is_agent_project(project) or is_deleted_agent(project):
        return None
    if (
        task.kind != "automation"
        or task.state != "active"
        or is_sweep(task)
        or task.project_id != project.id
    ):
        return None
    if task.user_id != scheduled_task_owner_id(project.user_id):
        return None
    if (agent_block(project.config) or {}).get(SWEEP_ADDED_KEY) is not None:
        return None
    if any(
        other.project_id == project.id and is_sweep(other)
        for other in task_store.list(owner_user_id=task.user_id, kinds=("automation",))
    ):
        # The agent made its own; marking the board keeps later runs from listing again.
        _mark_added(project_store, project)
        return None
    sweep_id = sweep_task_id(project.id)
    if task_store.get(sweep_id) is not None:
        return None
    if not _mark_added(project_store, project):
        return None
    managed = task.execution_target == "managed_sandbox"
    try:
        sweep = task_store.create(
            sweep_id,
            SWEEP_AUTOMATION_NAME,
            SWEEP_PROMPT,
            SWEEP_RRULE,
            task.user_id,
            task.agent_id,
            task.timezone,
            max_cost_usd=SWEEP_MAX_COST_USD,
            session_mode="new",
            # A managed sandbox is bound per task, so the sweep gets its own.
            host_id=None if managed else task.host_id,
            workspace=None if managed else task.workspace,
            project_id=project.id,
            execution_target=task.execution_target,
        )
    except Exception:
        # The mark keeps a failed write from repeating on every run.
        if task_store.get(sweep_id) is not None:
            _logger.info("omni sweep: agent %s's sweep was added by another run", project.id)
        else:
            _logger.exception("omni sweep: could not add the sweep to agent %s", project.id)
        return None
    _tell_owner(conversation_store, factory, project)
    return sweep


def _mark_added(project_store: ProjectStore, project: Project) -> bool:
    """Mark the board as given its sweep before making it; ``False`` when it already was."""
    current = project_store.get(project.id, user_id=project.user_id)
    block = agent_block(current.config) if current is not None else None
    if (
        current is None
        or block is None
        or block.get(SWEEP_ADDED_KEY) is not None
        # The agent may have been deleted while its run's reply was awaited.
        or is_deleted_agent(current)
    ):
        return False
    updated = project_store.update(
        project.id,
        user_id=project.user_id,
        config={
            **current.config,
            OMNI_AGENT_CONFIG_KEY: {**block, SWEEP_ADDED_KEY: int(time.time())},
        },
    )
    return updated is not None


def _tell_owner(
    conversation_store: ConversationStore, factory: FactoryRuntime | None, project: Project
) -> None:
    """Say once, in the agent's chat, that the sweep was added; an unopened chat hears nothing."""
    from omnigent.omni_agents.notice import record_budget_stop_notice
    from omnigent.server.omni_agents import OmniAgent, OmniAgentThreads

    agent = OmniAgent.from_project(project)
    if factory is None or agent is None or not project.user_id:
        return
    try:
        thread_id = OmniAgentThreads(conversation_store, factory.permission_store).current(
            project.user_id, agent
        )
        if thread_id is None:
            return
        label_key = (
            SWEEP_NOTICE_LABEL_PREFIX + hashlib.sha256(project.id.encode()).hexdigest()[:32]
        )
        record_budget_stop_notice(conversation_store, thread_id, label_key, SWEEP_NOTICE_TEXT)
    except Exception:
        _logger.exception("omni sweep: could not tell agent %s's owner", project.id)


def note_sweep_made(
    project_store: ProjectStore, task: ScheduledTask, *, owner: str | None
) -> None:
    """Mark *task*'s board once a sweep is made on it, by anyone, so deleting it is final.

    :param owner: Who the board's project is read as: the owner of *task*.
    """
    if not is_sweep(task) or task.project_id is None:
        return
    project = project_store.get(task.project_id, user_id=owner)
    if project is not None and is_agent_project(project):
        _mark_added(project_store, project)
