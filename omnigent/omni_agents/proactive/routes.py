"""REST surface for proactive automation, mounted under ``/v1/omni-agents/{agent_id}/proactive``.

The handlers call the same operations the agent tools use, so a REST caller
and an agent cannot record different things for the same event. Missing
records return 404; invalid input and state conflicts return 422.

This module does not know how callers are authenticated. The caller supplies
``authorize_agent``, which runs before every route for the path's agent.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, StringConstraints

from omnigent.db.db_models import current_workspace_id
from omnigent.db.utils import now_epoch
from omnigent.omni_agents.proactive.category_discovery import CategoryDiscoveryEngine
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager
from omnigent.omni_agents.proactive.models import (
    AgentShape,
    CategoryDiscoveryState,
    DomainScopeConfig,
    LiveWatchState,
)
from omnigent.omni_agents.proactive.notices import SystemNoticeSink
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.omni_agents.proactive.tools import (
    CategoryDiscoverFields,
    CategoryResolveFields,
    LiveWatchResolveFields,
    LiveWatchStartFields,
    LiveWatchUpdateFields,
    SweepOutcomeFields,
    discovery_payload,
    dump_record,
    record_sweep_outcome,
    resolve_live_watch_async,
    start_live_watch_async,
)

# Longest single source id a domain scope may name.
_MAX_SOURCE_ID_CHARS = 128
_SourceId = Annotated[str, StringConstraints(max_length=_MAX_SOURCE_ID_CHARS)]

# Decides whether the request may act on the path's agent. It raises to refuse, and may be async.
AgentAuthorizer = Callable[[Request, str], Awaitable[None] | None]


class DomainScopeBody(BaseModel, frozen=True):
    shape: AgentShape
    allowed_sources: list[_SourceId] = Field(default_factory=list, max_length=200)
    explicit_personal_sources: list[_SourceId] = Field(default_factory=list, max_length=50)


@contextmanager
def _http_errors() -> Iterator[None]:
    """Map a missing record to 404, and invalid input or a state conflict to 422."""
    try:
        yield
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"no record for {exc.args[0]!r}") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


def _authorization_dependency(authorize_agent: AgentAuthorizer) -> Callable[..., Awaitable[None]]:
    # A sync authorizer reads permission and agent stores, so it runs off the event loop.
    async def _authorize(request: Request, agent_id: str) -> None:
        if inspect.iscoroutinefunction(authorize_agent):
            await authorize_agent(request, agent_id)
            return
        outcome = await asyncio.to_thread(authorize_agent, request, agent_id)
        if inspect.isawaitable(outcome):
            await outcome

    return _authorize


def create_proactive_router(
    store: ProactiveStore,
    *,
    watch_manager: LiveWatchManager,
    discovery_engine: CategoryDiscoveryEngine | None = None,
    notice_sink: SystemNoticeSink | None = None,
    authorize_agent: AgentAuthorizer | None = None,
    active_goal_titles: Callable[[str], Sequence[str]] | None = None,
    caller_user_id: Callable[[Request], str | None] | None = None,
) -> APIRouter:
    """Build the proactive router over *store*.

    :param watch_manager: The single writer for live watches, shared with the agent
        tools. Watch start and resolve go through it, never straight to the store.
    :param discovery_engine: Used to resolve category asks. Defaults to an
        engine with no investigation launcher or goal adopter. Without a launcher
        ``POST /discoveries`` answers 503, and ``adopt`` is refused until a real
        adopter is wired in.
    :param notice_sink: Where sweep failures are surfaced. Without one, outcomes
        are still recorded but no notice is emitted.
    :param authorize_agent: Called with the request and the path's agent id before
        every route. Raise to refuse. ``None`` leaves authorization to the caller
        that mounts the router.
    :param active_goal_titles: Returns the titles of the agent's active Goals, so a
        category a Goal already covers is not asked about again.
    :param caller_user_id: Returns the authenticated user for the request. A discovery
        records it as its owner, which the adopted Goal is created for.
    """
    engine = discovery_engine or CategoryDiscoveryEngine(store)
    goal_titles = active_goal_titles or (lambda _agent_id: ())
    dependencies = [Depends(_authorization_dependency(authorize_agent))] if authorize_agent else []
    router = APIRouter(
        prefix="/v1/omni-agents/{agent_id}/proactive",
        tags=["proactive"],
        dependencies=dependencies,
    )

    @router.get("/outcomes")
    def list_outcomes(
        agent_id: str,
        scheduled_task_id: str | None = Query(default=None, max_length=128),
        goal_id: str | None = Query(default=None, max_length=128),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        outcomes = store.list_sweep_outcomes(
            agent_id=agent_id, scheduled_task_id=scheduled_task_id, goal_id=goal_id, limit=limit
        )
        return {"outcomes": [dump_record(o) for o in outcomes], "count": len(outcomes)}

    @router.post("/outcomes", status_code=201)
    def record_outcome(agent_id: str, body: SweepOutcomeFields) -> dict[str, Any]:
        with _http_errors():
            stored, notice_emitted = record_sweep_outcome(
                store, notice_sink, agent_id, body, now=now_epoch()
            )
        return {"outcome": dump_record(stored), "notice_emitted": notice_emitted}

    @router.get("/watches")
    def list_watches(
        agent_id: str,
        goal_id: str | None = Query(default=None, max_length=128),
        state: LiveWatchState | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        watches = store.list_live_watches(
            agent_id=agent_id, goal_id=goal_id, state=state, limit=limit
        )
        return {"watches": [dump_record(w) for w in watches], "count": len(watches)}

    # Watch writes are async so the manager arms its timer on the serving event loop
    # while offloading synchronous store reads/writes via asyncio.to_thread.
    @router.post("/watches", status_code=201)
    async def create_watch(agent_id: str, body: LiveWatchStartFields) -> dict[str, Any]:
        with _http_errors():
            watch = await start_live_watch_async(watch_manager, agent_id, body, now=now_epoch())
        return {"watch": dump_record(watch)}

    @router.post("/watches/{watch_id}/resolve")
    async def resolve_watch(
        agent_id: str, watch_id: str, body: LiveWatchResolveFields
    ) -> dict[str, Any]:
        with _http_errors():
            watch, moved = await resolve_live_watch_async(
                watch_manager,
                store,
                agent_id=agent_id,
                watch_id=watch_id,
                state=body.state,
                resolution_summary=body.resolution_summary,
            )
            if not moved:
                raise ValueError(f"watch is already {watch.state.value}")
        return {"resolved": True, "watch": dump_record(watch)}

    @router.patch("/watches/{watch_id}")
    async def update_watch(
        agent_id: str, watch_id: str, body: LiveWatchUpdateFields
    ) -> dict[str, Any]:
        with _http_errors():
            existing = await asyncio.to_thread(store.get_live_watch, watch_id)
            if existing is None or existing.agent_id != agent_id:
                raise KeyError(f"unknown watch {watch_id!r}")
            if existing.state is not LiveWatchState.ACTIVE:
                raise ValueError(f"watch is already {existing.state.value}")
            updated = await watch_manager.update_watch_async(
                watch_id,
                title=body.title,
                target_ref=body.target_ref,
                check_interval_seconds=body.check_interval_seconds,
            )
            if updated is None:
                raise ValueError("watch is no longer active")
        return {"watch": dump_record(updated)}

    @router.get("/notices")
    def list_notices(
        agent_id: str,
        include_resolved: bool = False,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        notices = store.list_notices(
            agent_id=agent_id, include_resolved=include_resolved, limit=limit
        )
        return {"notices": [dump_record(n) for n in notices], "count": len(notices)}

    @router.post("/notices/{notice_id}/resolve")
    def resolve_notice(agent_id: str, notice_id: str) -> dict[str, Any]:
        notice = store.resolve_notice(notice_id, agent_id=agent_id)
        if notice is None:
            raise HTTPException(status_code=404, detail=f"no notice {notice_id!r}")
        return {"notice": dump_record(notice)}

    @router.get("/discoveries")
    def list_discoveries(
        agent_id: str,
        state: CategoryDiscoveryState | None = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        records = store.list_category_discoveries(agent_id=agent_id, state=state, limit=limit)
        return {"discoveries": [dump_record(r) for r in records], "count": len(records)}

    @router.post("/discoveries")
    def create_discovery(
        agent_id: str, body: CategoryDiscoverFields, request: Request
    ) -> dict[str, Any]:
        # Fail closed: with no read-only launcher nothing can be read, so the ask is never made.
        if not engine.has_investigation_launcher:
            raise HTTPException(
                status_code=503,
                detail="no read-only investigation launcher is configured",
            )
        owner_user_id = caller_user_id(request) if caller_user_id is not None else None
        with _http_errors():
            result = engine.discover(
                agent_id=agent_id,
                category_name=body.category_name,
                source=body.source,
                evidence_refs=body.evidence_refs,
                recurrence_count=body.recurrence_count,
                active_goal_titles=tuple(goal_titles(agent_id)),
                owner_user_id=owner_user_id,
                now=now_epoch(),
            )
        return discovery_payload(result)

    @router.post("/discoveries/{discovery_id}/resolve")
    def resolve_discovery(
        agent_id: str, discovery_id: str, body: CategoryResolveFields
    ) -> dict[str, Any]:
        with _http_errors():
            current = store.get_category_discovery(discovery_id)
            if current is None or current.agent_id != agent_id:
                raise KeyError(discovery_id)
            record = engine.resolve(
                discovery_id=discovery_id,
                decision=body.decision,
                goal_title=body.goal_title,
                goal_description=body.goal_description,
            )
        return {"discovery": dump_record(record)}

    @router.get("/domain-scope")
    def get_domain_scope(agent_id: str) -> dict[str, Any]:
        scope = store.get_domain_scope(agent_id)
        if scope is None:
            raise HTTPException(status_code=404, detail="no domain scope configured")
        return dump_record(scope)

    @router.put("/domain-scope")
    def put_domain_scope(agent_id: str, body: DomainScopeBody) -> dict[str, Any]:
        with _http_errors():
            config = DomainScopeConfig(
                agent_id=agent_id,
                workspace_id=current_workspace_id(),
                shape=body.shape,
                allowed_sources=tuple(body.allowed_sources),
                explicit_personal_sources=tuple(body.explicit_personal_sources),
                updated_at=now_epoch(),
            )
            store.upsert_domain_scope(config)
        return dump_record(config)

    return router


def create_proactive_workspace_router(
    store: ProactiveStore,
    *,
    authorized_agent_ids: Callable[[Request], set[str] | None] | None = None,
) -> APIRouter:
    """Workspace-level proactive read routes under ``/v1/omni-agents/proactive``.

    ``authorized_agent_ids`` returns the set of agent IDs the caller may view, or
    ``None`` when the caller is authorized for every agent in the workspace (e.g.
    an admin or local single-user runtime).
    """
    router = APIRouter(prefix="/v1/omni-agents/proactive", tags=["proactive"])

    @router.get("/watches")
    def list_workspace_watches(
        request: Request,
        state: LiveWatchState | None = LiveWatchState.ACTIVE,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        allowed = None if authorized_agent_ids is None else authorized_agent_ids(request)
        watches = store.list_live_watches(state=state, limit=limit)
        if allowed is not None:
            watches = [w for w in watches if w.agent_id in allowed]
        return {"watches": [dump_record(w) for w in watches], "count": len(watches)}

    return router


__all__ = ["AgentAuthorizer", "DomainScopeBody", "create_proactive_router"]
