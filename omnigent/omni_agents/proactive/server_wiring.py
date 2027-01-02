"""Mounts the proactive REST surface and its shared services on a FastAPI app.

This is the only proactive module that depends on the server. It supplies the
caller authorization that ``routes`` receives as a plain callable.
"""

from __future__ import annotations

from fastapi import FastAPI, Request

from omnigent.db.utils import SchemaPolicy
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.proactive.category_discovery import CategoryDiscoveryEngine
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager, WatchCheckResult
from omnigent.omni_agents.proactive.models import LiveWatchRecord, SweepErrorCode
from omnigent.omni_agents.proactive.notices import PersistentSystemNoticeSink
from omnigent.omni_agents.proactive.routes import AgentAuthorizer, create_proactive_router
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.server.auth import AuthProvider, effective_admin, local_single_user_enabled
from omnigent.server.routes._auth_helpers import require_agent_owner, require_user
from omnigent.stores.agent_store import AgentStore
from omnigent.stores.permission_store import PermissionStore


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
) -> AgentAuthorizer:
    """Require a user, and the agent's owner or a workspace admin, when permissions are set."""

    def authorize(request: Request, agent_id: str) -> None:
        user_id = require_user(request, auth_provider)
        if permission_store is None or local_single_user_enabled():
            return
        if user_id is not None and effective_admin(permission_store.is_admin(user_id)):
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
) -> ProactiveStore:
    """Mount the proactive routes and expose their services on ``app.state``.

    :param app: The application to mount on.
    :param storage_location: SQLAlchemy database URI holding the proactive tables.
    :param schema_policy: ``"create"`` creates missing tables; ``"verify"`` skips DDL writes.
    :param auth_provider: Requires an authenticated caller on every route when set.
    :param permission_store: When set (and not the local single-user runtime), only
        the agent's owner or a workspace admin may use its proactive routes.
    :param agent_store: Looks up the agent's owner for that check.
    :returns: The store, so the caller can share it with other components.
    """
    store = ProactiveStore(storage_location, schema_policy=schema_policy)
    notice_sink = PersistentSystemNoticeSink(store)
    discovery_engine = CategoryDiscoveryEngine(store)
    watch_manager = LiveWatchManager(store, on_check=_no_live_checker, notice_sink=notice_sink)
    app.state.omni_proactive_store = store
    app.state.omni_proactive_notice_sink = notice_sink
    app.state.omni_proactive_discovery_engine = discovery_engine
    app.state.omni_proactive_watch_manager = watch_manager
    app.include_router(
        create_proactive_router(
            store,
            watch_manager=watch_manager,
            discovery_engine=discovery_engine,
            notice_sink=notice_sink,
            authorize_agent=_agent_authorizer(auth_provider, permission_store, agent_store),
        ),
        tags=["omni_proactive"],
    )
    return store


__all__ = ["mount_proactive"]
