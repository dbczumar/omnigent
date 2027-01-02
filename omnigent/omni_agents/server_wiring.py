"""Server wiring for Omni Agents Pillar 3 (Goals store, access resolver, and routes)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI

from omnigent.db.utils import SchemaPolicy, get_or_create_engine
from omnigent.errors import OmnigentError
from omnigent.omni_agents.goal_routes import create_omni_goals_router
from omnigent.omni_agents.goals import AgentGoalAccess, GoalStore, PauseScheduledTask
from omnigent.server.auth import LEVEL_MANAGE, AuthProvider
from omnigent.stores.project_store.access import (
    MAX_LEVELS_BATCH,
    DefaultProjectAccessProvider,
)
from omnigent.util.uuid import parse_uuid

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.stores.project_store import ProjectStore
    from omnigent.stores.project_store.access import ProjectAccessProvider
    from omnigent.stores.scheduled_task_store import ScheduledTaskStore

_logger = logging.getLogger(__name__)

# Most projects one caller's list may enumerate; beyond it the list stops early.
MAX_ACCESSIBLE_AGENTS = 1000
_PROJECT_PAGE_SIZE = 200


def _normalize_or_none(value: str) -> str | None:
    # normalize_uuid passes malformed ids through verbatim, which would reach SQL as a bind error.
    return parse_uuid(value)


def _batches(ids: Sequence[str]) -> list[list[str]]:
    return [
        list(ids[start : start + MAX_LEVELS_BATCH])
        for start in range(0, len(ids), MAX_LEVELS_BATCH)
    ]


class ProjectAccessGoalResolver:
    """Resolves caller access to Omni Agents through the project store and access provider.

    Every project is an Omni Agent. The owner (``projects.user_id``) holds MANAGE. Other
    callers reach a project only while Factory is on for them, and then at the level the
    access provider grants. With Factory off, a non-owner gets no access at all.
    """

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        project_access_provider: ProjectAccessProvider,
        factory_enabled_for: Callable[[str | None], bool] | None,
    ) -> None:
        self._project_store = project_store
        self._access = project_access_provider
        self._factory_enabled_for = factory_enabled_for

    def _factory_enabled(self, user_id: str) -> bool:
        return self._factory_enabled_for is not None and self._factory_enabled_for(user_id)

    def resolve_agent(self, user_id: str | None, agent_id: str) -> AgentGoalAccess | None:
        """Return the caller's access to *agent_id*, or ``None`` if unknown or not visible."""
        norm_id = _normalize_or_none(agent_id)
        if norm_id is None:
            return None
        project = self._project_store.get_for_access([norm_id]).get(norm_id)
        if project is None:
            return None
        # With auth disabled there is no caller to check, so the project is the caller's.
        # An ownerless project never makes an authenticated caller its owner.
        if user_id is None or project.user_id == user_id:
            return AgentGoalAccess(
                agent_id=project.id,
                agent_name=project.name,
                level=LEVEL_MANAGE,
                is_owner=True,
            )
        if not self._factory_enabled(user_id):
            return None
        level = self._access.level(project, user_id)
        if level is None:
            return None
        return AgentGoalAccess(
            agent_id=project.id,
            agent_name=project.name,
            level=level,
            is_owner=False,
            is_shared=True,
        )

    def list_accessible_agents(self, user_id: str | None) -> Sequence[AgentGoalAccess]:
        """Return every agent the caller may read, owned ones first, bounded by the cap."""
        result: dict[str, AgentGoalAccess] = {
            project.id: AgentGoalAccess(
                agent_id=project.id,
                agent_name=project.name,
                level=LEVEL_MANAGE,
                is_owner=True,
            )
            for project in self._owned_projects(user_id)
        }
        if user_id is None or not self._factory_enabled(user_id):
            return list(result.values())

        shared_ids = [pid for pid in self._shared_project_ids(user_id) if pid not in result]
        granted: dict[str, int] = {}
        for batch in _batches(shared_ids):
            granted.update(self._access.levels(batch, user_id))
        granted_ids = [pid for pid in granted if pid not in result]
        projects: dict[str, Project] = {}
        for batch in _batches(granted_ids):
            projects.update(self._project_store.get_for_access(batch))
        for pid in granted_ids:
            project = projects.get(pid)
            if project is None:
                continue
            result[pid] = AgentGoalAccess(
                agent_id=pid,
                agent_name=project.name,
                level=granted[pid],
                is_owner=False,
                is_shared=True,
            )
        return list(result.values())

    def _owned_projects(self, user_id: str | None) -> list[Project]:
        projects: list[Project] = []
        after_id: str | None = None
        while len(projects) < MAX_ACCESSIBLE_AGENTS:
            page, has_more = self._project_store.list_page(
                user_id=user_id,
                limit=min(_PROJECT_PAGE_SIZE, MAX_ACCESSIBLE_AGENTS - len(projects)),
                after_id=after_id,
            )
            projects.extend(page)
            if not has_more or not page:
                break
            after_id = page[-1].id
        return projects

    def _shared_project_ids(self, user_id: str) -> list[str]:
        ids: list[str] = []
        after: str | None = None
        while len(ids) < MAX_ACCESSIBLE_AGENTS:
            page = self._access.shared_with_me(
                user_id,
                after=after,
                limit=min(_PROJECT_PAGE_SIZE, MAX_ACCESSIBLE_AGENTS - len(ids)),
            )
            ids.extend(page.items)
            if page.next_cursor is None or not page.items:
                break
            after = page.next_cursor
        return ids


def scheduled_task_pauser(scheduled_task_store: ScheduledTaskStore) -> PauseScheduledTask:
    """Build the callback that pauses one scheduled task on behalf of a goal's pause.

    Only the task's own creator is paused. A Manager who pauses a shared agent's goal
    leaves other users' automations running, since the goal pause is not theirs to apply.
    """

    def pause(task_id: str, actor_user_id: str | None) -> bool:
        task = scheduled_task_store.get(task_id)
        if task is None or task.state != "active":
            return False
        if actor_user_id is not None and task.user_id != actor_user_id:
            _logger.info(
                "Left scheduled task %s running: it belongs to another user than the goal pauser",
                task_id,
            )
            return False
        try:
            updated = scheduled_task_store.update(task_id, state="paused")
        except OmnigentError:
            _logger.info(
                "Scheduled task %s could not be paused for a goal", task_id, exc_info=True
            )
            return False
        return updated is not None and updated.state == "paused"

    return pause


def register_omni_goals(
    app: FastAPI,
    *,
    auth_provider: AuthProvider | None,
    storage_location: str,
    project_store: ProjectStore,
    schema_policy: SchemaPolicy = "create",
    project_access_provider: ProjectAccessProvider | None = None,
    factory_enabled_for: Callable[[str | None], bool] | None = None,
    scheduled_task_store: ScheduledTaskStore | None = None,
) -> GoalStore:
    """Instantiate ``GoalStore``, attach to ``app.state``, and mount Goal REST routes."""
    engine = get_or_create_engine(storage_location, schema_policy=schema_policy)
    pause = (
        scheduled_task_pauser(scheduled_task_store) if scheduled_task_store is not None else None
    )
    goal_store = GoalStore(engine=engine, pause_scheduled_task=pause)
    resolver = ProjectAccessGoalResolver(
        project_store=project_store,
        project_access_provider=project_access_provider or DefaultProjectAccessProvider(),
        factory_enabled_for=factory_enabled_for,
    )
    app.state.goal_store = goal_store
    app.state.goal_access_resolver = resolver
    app.include_router(
        create_omni_goals_router(
            auth_provider,
            goal_store_getter=lambda: app.state.goal_store,
            access_resolver=resolver,
            enabled_for=factory_enabled_for,
        ),
    )
    return goal_store


def register_omni_goals_from_project_store(
    app: FastAPI,
    *,
    auth_provider: AuthProvider | None,
    project_store: Any,
    project_access_provider: ProjectAccessProvider | None = None,
    factory_enabled_for: Callable[[str | None], bool] | None = None,
    scheduled_task_store: ScheduledTaskStore | None = None,
) -> GoalStore | None:
    """Mount Goal routes when *project_store* exposes a SQLAlchemy ``storage_location``."""
    storage_location = getattr(project_store, "storage_location", None)
    if not isinstance(storage_location, str) or not storage_location:
        return None
    return register_omni_goals(
        app,
        auth_provider=auth_provider,
        storage_location=storage_location,
        project_store=project_store,
        project_access_provider=project_access_provider,
        factory_enabled_for=factory_enabled_for,
        scheduled_task_store=scheduled_task_store,
    )
