"""Mounts the proactive REST surface and its shared services on a FastAPI app.

This is the only proactive module that depends on the server. It supplies the
caller authorization that ``routes`` receives as a plain callable, and the
lifespan hooks that re-arm and stop live watches.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

from fastapi import FastAPI, Request

from omnigent.db.utils import SchemaPolicy
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.agent_service import OmniAgentService
from omnigent.omni_agents.proactive.category_discovery import (
    CategoryDiscoveryEngine,
    GoalAdopter,
    ReadOnlyInvestigationLauncher,
)
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager, WatchCheckResult
from omnigent.omni_agents.proactive.models import LiveWatchRecord, SweepErrorCode
from omnigent.omni_agents.proactive.notices import PersistentSystemNoticeSink
from omnigent.omni_agents.proactive.routes import (
    AgentAuthorizer,
    create_proactive_router,
    create_proactive_workspace_router,
)
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.server.auth import AuthProvider, effective_admin, local_single_user_enabled
from omnigent.server.routes._auth_helpers import require_agent_owner, require_user
from omnigent.stores.agent_store import AgentStore
from omnigent.stores.permission_store import PermissionStore
from omnigent.stores.project_store import ProjectStore

_logger = logging.getLogger(__name__)


async def _no_live_checker(watch: LiveWatchRecord) -> WatchCheckResult:
    """Fail closed: with no checker configured, a watch never resolves on its own."""
    return WatchCheckResult(
        error_code=SweepErrorCode.CONNECTOR_MISSING,
        summary=f"no live checker is configured for {watch.source}",
    )


def _agent_authorizer(
    auth_provider: AuthProvider | None,
    permission_store: PermissionStore | None,
    agent_store: AgentStore | None,
    project_store: ProjectStore | None = None,
) -> AgentAuthorizer:
    """Require a user, and the agent's owner or a workspace admin, when permissions are set.

    An Omni Agent lives in ``project_store``, so its owner is checked there first; the
    legacy ``agent_store`` answers only for an agent that is not an Omni Agent project.
    """

    def authorize(request: Request, agent_id: str) -> None:
        user_id = require_user(request, auth_provider)
        if permission_store is None or local_single_user_enabled():
            return
        if user_id is not None and effective_admin(permission_store.is_admin(user_id)):
            return
        if (
            project_store is not None
            and user_id is not None
            and OmniAgentService(project_store).get_agent(agent_id, user_id) is not None
        ):
            return
        agent = None if agent_store is None else agent_store.get(agent_id)
        if agent is None:
            raise OmnigentError(
                f"{user_id!r} may not act on agent {agent_id!r}",
                code=ErrorCode.FORBIDDEN,
            )
        require_agent_owner(user_id, agent, permission_store)

    return authorize


def mount_proactive(
    app: FastAPI,
    *,
    storage_location: str,
    schema_policy: SchemaPolicy = "create",
    auth_provider: AuthProvider | None = None,
    permission_store: PermissionStore | None = None,
    agent_store: AgentStore | None = None,
    project_store: ProjectStore | None = None,
    investigation_launcher: ReadOnlyInvestigationLauncher | None = None,
    goal_adopter: GoalAdopter | None = None,
    active_goal_titles: Callable[[str], Sequence[str]] | None = None,
) -> ProactiveStore:
    """Mount the proactive routes and expose their services on ``app.state``.

    :param app: The application to mount on.
    :param storage_location: SQLAlchemy database URI holding the proactive tables.
    :param schema_policy: ``"create"`` creates missing tables; ``"verify"`` skips DDL writes.
    :param auth_provider: Requires an authenticated caller on every route when set.
    :param permission_store: When set (and not the local single-user runtime), only
        the agent's owner or a workspace admin may use its proactive routes.
    :param agent_store: Looks up the owner of a legacy, non-Omni-Agent agent for that check.
    :param project_store: Looks up the owner of an Omni Agent for that check; checked first.
    :param investigation_launcher: Starts the read-only investigation of a new
        category. Without one, ``POST /discoveries`` answers 503.
    :param goal_adopter: Creates the Goal an adopted category becomes. Without one,
        adopting a category is refused.
    :param active_goal_titles: Titles of each agent's active Goals, so a category a
        Goal covers is not asked about.
    :returns: The store, so the caller can share it with other components.
    """
    store = ProactiveStore(storage_location, schema_policy=schema_policy)
    notice_sink = PersistentSystemNoticeSink(store)
    discovery_engine = CategoryDiscoveryEngine(
        store, investigation_launcher=investigation_launcher, goal_adopter=goal_adopter
    )
    watch_manager = LiveWatchManager(store, on_check=_no_live_checker, notice_sink=notice_sink)
    app.state.omni_proactive_store = store
    app.state.omni_proactive_notice_sink = notice_sink
    app.state.omni_proactive_discovery_engine = discovery_engine
    app.state.omni_proactive_watch_manager = watch_manager
    app.state.omni_proactive_active_goal_titles = active_goal_titles

    def authorized_agent_ids(request: Request) -> set[str] | None:
        user_id = require_user(request, auth_provider)
        if permission_store is None or local_single_user_enabled():
            return None
        if user_id is not None and effective_admin(permission_store.is_admin(user_id)):
            return None
        allowed: set[str] = set()
        if project_store is not None and user_id is not None:
            allowed.update(
                agent.id for agent in OmniAgentService(project_store).list_agents(user_id)
            )
        if agent_store is not None and user_id is not None:
            allowed.update(
                agent.id for agent in agent_store.list_user_agents(user_id, limit=500).data
            )
        return allowed

    app.include_router(
        create_proactive_workspace_router(
            store,
            authorized_agent_ids=authorized_agent_ids,
        ),
        tags=["omni_proactive"],
    )
    app.include_router(
        create_proactive_router(
            store,
            watch_manager=watch_manager,
            discovery_engine=discovery_engine,
            notice_sink=notice_sink,
            authorize_agent=_agent_authorizer(
                auth_provider, permission_store, agent_store, project_store
            ),
            active_goal_titles=active_goal_titles,
            caller_user_id=lambda request: require_user(request, auth_provider),
        ),
        tags=["omni_proactive"],
    )
    return store


def rehydrate_proactive_watches(app: FastAPI) -> int:
    """Re-arm the active live watches after a restart. Returns how many were re-armed.

    Timers do not survive a process exit, so a watch that was active before the restart
    is checked again only once this runs. A failure is logged, not raised: a watch
    store error must not keep the server from starting.
    """
    manager: LiveWatchManager | None = getattr(app.state, "omni_proactive_watch_manager", None)
    if manager is None:
        return 0
    try:
        return manager.rehydrate_active_watches()
    except Exception:
        _logger.exception("could not re-arm active live watches")
        return 0


def stop_proactive_watches(app: FastAPI) -> None:
    """Cancel every armed live-watch timer on shutdown. The watches stay active in the store."""
    manager: LiveWatchManager | None = getattr(app.state, "omni_proactive_watch_manager", None)
    if manager is not None:
        manager.stop()


__all__ = ["mount_proactive", "rehydrate_proactive_watches", "stop_proactive_watches"]
