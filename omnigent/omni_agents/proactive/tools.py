"""Typed tools automation runs call to report outcomes, watch live targets, and adopt categories.

Each tool has a strict Pydantic input model, and its JSON schema is generated
from that model, so the schema the model sees and the validation the
dispatcher applies cannot drift apart. Results are structured dicts. No
free-text markers are parsed anywhere in this module.

The calling agent is never named by the model. :meth:`ProactiveToolDispatcher.dispatch`
takes ``caller_agent_id`` from trusted context, and every tool acts only on that agent's records.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnigent.db.db_models import current_workspace_id
from omnigent.db.utils import now_epoch
from omnigent.omni_agents.proactive.category_discovery import (
    CategoryDiscoveryEngine,
    CategoryDiscoveryResult,
)
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager
from omnigent.omni_agents.proactive.models import (
    LIVE_WATCH_MAX_INTERVAL_SECONDS,
    CategoryDiscoveryState,
    DiscoveredCategorySignal,
    LiveWatchKind,
    LiveWatchRecord,
    LiveWatchState,
    SourceReadError,
    SweepErrorCode,
    SweepOutcomeRecord,
)
from omnigent.omni_agents.proactive.notices import SystemNoticeSink, emit_sweep_error_notice
from omnigent.omni_agents.proactive.store import ProactiveStore

TOOL_REPORT_OUTCOME = "sys_sweep_report_outcome"
TOOL_LIVE_WATCH_START = "sys_live_watch_start"
TOOL_LIVE_WATCH_RESOLVE = "sys_live_watch_resolve"
TOOL_LIVE_WATCH_LIST = "sys_live_watch_list"
TOOL_CATEGORY_DISCOVER = "sys_category_discover"
TOOL_CATEGORY_RESOLVE = "sys_category_resolve"
TOOL_CATEGORY_LIST = "sys_category_list"

# Caps on list fields a model may send in one outcome, so one run cannot flood the store.
MAX_OUTCOME_ITEMS = 20
MAX_OUTCOME_CATEGORIES = 5

_DEFAULT_WATCH_TTL_SECONDS = 86_400
_MIN_WATCH_TTL_SECONDS = 60
_MAX_WATCH_TTL_SECONDS = 604_800

# Identity comes from trusted context only. A model-supplied value is dropped, not honored.
_CALLER_FIELD = "agent_id"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SweepOutcomeFields(_Strict):
    """The typed result of one sweep run. The reporting agent is not part of it."""

    run_id: str = Field(min_length=1, max_length=128)
    scheduled_task_id: str = Field(min_length=1, max_length=128)
    goal_id: str | None = Field(default=None, max_length=128)
    items_found: int = Field(ge=0)
    tasks_filed: list[str] = Field(default_factory=list, max_length=MAX_OUTCOME_ITEMS)
    sources_read: list[str] = Field(default_factory=list, max_length=MAX_OUTCOME_ITEMS)
    sources_failed: list[SourceReadError] = Field(
        default_factory=list, max_length=MAX_OUTCOME_ITEMS
    )
    error_code: SweepErrorCode | None = None
    summary: str = Field(default="", max_length=4000)
    categories_discovered: list[DiscoveredCategorySignal] = Field(
        default_factory=list, max_length=MAX_OUTCOME_CATEGORIES
    )


class LiveWatchStartFields(_Strict):
    goal_id: str | None = Field(default=None, max_length=128)
    task_id: str | None = Field(default=None, max_length=128)
    kind: LiveWatchKind
    target_ref: str = Field(min_length=1, max_length=512)
    source: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=256)
    check_interval_seconds: int = Field(default=60, ge=15, le=LIVE_WATCH_MAX_INTERVAL_SECONDS)
    ttl_seconds: int = Field(
        default=_DEFAULT_WATCH_TTL_SECONDS, ge=_MIN_WATCH_TTL_SECONDS, le=_MAX_WATCH_TTL_SECONDS
    )


class LiveWatchResolveFields(_Strict):
    """An agent or REST caller settles a watch. Expiry belongs to the manager, not callers."""

    state: Literal["resolved", "canceled"]
    resolution_summary: str | None = Field(default=None, max_length=4000)


class LiveWatchUpdateFields(_Strict):
    """Editable scope and cadence fields for an active live watch."""

    title: str | None = Field(default=None, min_length=1, max_length=256)
    target_ref: str | None = Field(default=None, min_length=1, max_length=512)
    check_interval_seconds: int | None = Field(
        default=None, ge=15, le=LIVE_WATCH_MAX_INTERVAL_SECONDS
    )


class LiveWatchListFields(_Strict):
    goal_id: str | None = Field(default=None, max_length=128)
    state: LiveWatchState | None = None
    limit: int = Field(default=100, ge=1, le=500)


class CategoryDiscoverFields(_Strict):
    category_name: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=128)
    evidence_refs: list[str] = Field(default_factory=list, max_length=50)
    recurrence_count: int = Field(default=1, ge=1)


class CategoryResolveFields(_Strict):
    decision: Literal["adopt", "decline", "dismiss"]
    goal_title: str | None = Field(default=None, max_length=200)
    goal_description: str = Field(default="", max_length=2000)


class CategoryListFields(_Strict):
    state: Literal["investigating", "proposed", "adopted", "declined", "dismissed"] | None = None
    limit: int = Field(default=100, ge=1, le=500)


class _ReportOutcomeInput(SweepOutcomeFields):
    """Tool input for ``sys_sweep_report_outcome``."""


class _WatchResolveToolInput(LiveWatchResolveFields):
    watch_id: str = Field(min_length=1, max_length=64)


class _CategoryResolveToolInput(CategoryResolveFields):
    discovery_id: str = Field(min_length=1, max_length=64)


def dump_record(record: BaseModel) -> dict[str, Any]:
    """JSON view of a stored record, as returned to an agent or a REST client."""
    return record.model_dump(mode="json")


def record_sweep_outcome(
    store: ProactiveStore,
    notice_sink: SystemNoticeSink | None,
    agent_id: str,
    fields: SweepOutcomeFields,
    *,
    now: int,
) -> tuple[SweepOutcomeRecord, bool]:
    """Store a sweep outcome and surface its failures. Returns ``(stored, notice_emitted)``.

    A retried run reports the same ``run_id``, so the stored row keeps its id.
    """
    record = SweepOutcomeRecord(
        id=uuid4().hex,
        workspace_id=current_workspace_id(),
        run_id=fields.run_id,
        scheduled_task_id=fields.scheduled_task_id,
        agent_id=agent_id,
        goal_id=fields.goal_id,
        items_found=fields.items_found,
        tasks_filed=tuple(fields.tasks_filed),
        sources_read=tuple(fields.sources_read),
        sources_failed=tuple(fields.sources_failed),
        error_code=fields.error_code,
        summary=fields.summary,
        categories_discovered=tuple(fields.categories_discovered),
        recorded_at=now,
    )
    stored = store.upsert_sweep_outcome(record)
    notice = None
    if notice_sink is not None:
        notice = emit_sweep_error_notice(notice_sink, stored)
    return stored, notice is not None


def build_live_watch_record(
    agent_id: str,
    fields: LiveWatchStartFields,
    *,
    now: int,
) -> LiveWatchRecord:
    """Build a new active :class:`LiveWatchRecord` for *agent_id*."""
    return LiveWatchRecord(
        id=uuid4().hex,
        workspace_id=current_workspace_id(),
        agent_id=agent_id,
        created_at=now,
        **fields.model_dump(),
    )


def start_live_watch(
    manager: LiveWatchManager,
    agent_id: str,
    fields: LiveWatchStartFields,
    *,
    now: int,
) -> LiveWatchRecord:
    """Start an active live watch for *agent_id* through the shared manager."""
    return manager.start_watch(build_live_watch_record(agent_id, fields, now=now))


async def start_live_watch_async(
    manager: LiveWatchManager,
    agent_id: str,
    fields: LiveWatchStartFields,
    *,
    now: int,
) -> LiveWatchRecord:
    """Start an active live watch with store writes off the async event loop."""
    return await manager.start_watch_async(build_live_watch_record(agent_id, fields, now=now))


def resolve_live_watch(
    manager: LiveWatchManager,
    store: ProactiveStore,
    *,
    agent_id: str,
    watch_id: str,
    state: Literal["resolved", "canceled"],
    resolution_summary: str | None,
) -> tuple[LiveWatchRecord, bool]:
    """Settle one of *agent_id*'s watches through the shared manager. Returns ``(watch, moved)``.

    A watch that already left ``ACTIVE`` is returned unchanged with ``moved``
    False, so a repeated resolution cannot overwrite the first one.

    :raises KeyError: If the watch does not exist or belongs to another agent.
    """
    watch = store.get_live_watch(watch_id)
    if watch is None or watch.agent_id != agent_id:
        raise KeyError(watch_id)
    summary = resolution_summary or ""
    if state == "resolved":
        moved = manager.resolve_watch(watch_id, summary)
    else:
        moved = manager.cancel_watch(watch_id, summary)
    current = store.get_live_watch(watch_id)
    assert current is not None  # the watch existed a moment ago in this workspace
    return current, moved


async def resolve_live_watch_async(
    manager: LiveWatchManager,
    store: ProactiveStore,
    *,
    agent_id: str,
    watch_id: str,
    state: Literal["resolved", "canceled"],
    resolution_summary: str | None,
) -> tuple[LiveWatchRecord, bool]:
    """Settle one of *agent_id*'s watches with store I/O off the async event loop."""
    watch = await asyncio.to_thread(store.get_live_watch, watch_id)
    if watch is None or watch.agent_id != agent_id:
        raise KeyError(watch_id)
    summary = resolution_summary or ""
    if state == "resolved":
        moved = await manager.resolve_watch_async(watch_id, summary)
    else:
        moved = await manager.cancel_watch_async(watch_id, summary)
    current = await asyncio.to_thread(store.get_live_watch, watch_id)
    assert current is not None  # the watch existed a moment ago in this workspace
    return current, moved


def discovery_payload(result: CategoryDiscoveryResult) -> dict[str, Any]:
    """JSON view of a discovery result, as returned to an agent or a REST client."""
    return {
        "is_new": result.is_new,
        "investigation_started": result.investigation_started,
        "suppressed_reason": result.suppressed_reason,
        "discovery": None if result.record is None else dump_record(result.record),
    }


def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"error": code, "message": message, **extra}


_Handler = Callable[[Any, str], dict[str, Any]]


class ProactiveToolDispatcher:
    """Validates a tool call's arguments and runs the matching operation for one caller."""

    def __init__(
        self,
        *,
        store: ProactiveStore,
        discovery_engine: CategoryDiscoveryEngine,
        notice_sink: SystemNoticeSink,
        watch_manager: LiveWatchManager,
        owner_user_id: str | None = None,
        active_goal_titles: Callable[[str], Sequence[str]] | None = None,
        clock: Callable[[], int] = now_epoch,
    ) -> None:
        """Bind the dispatcher to one owner's store, engines, and the shared watch manager.

        :param watch_manager: The single writer for live watches. The REST router must
            use the same instance, so a watch is armed and settled in one place.
        :param active_goal_titles: Returns the titles of the agent's active Goals,
            so a category a Goal already covers is not asked about again.
        :param clock: Source of ``now`` in epoch seconds; injected for tests.
        """
        self._store = store
        self._discovery = discovery_engine
        self._sink = notice_sink
        self._watches = watch_manager
        self._owner = owner_user_id
        self._goal_titles = active_goal_titles or (lambda _agent_id: ())
        self._clock = clock
        self._handlers: dict[str, tuple[type[BaseModel], _Handler]] = {
            TOOL_REPORT_OUTCOME: (_ReportOutcomeInput, self._report_outcome),
            TOOL_LIVE_WATCH_START: (LiveWatchStartFields, self._watch_start),
            TOOL_LIVE_WATCH_RESOLVE: (_WatchResolveToolInput, self._watch_resolve),
            TOOL_LIVE_WATCH_LIST: (LiveWatchListFields, self._watch_list),
            TOOL_CATEGORY_DISCOVER: (CategoryDiscoverFields, self._category_discover),
            TOOL_CATEGORY_RESOLVE: (_CategoryResolveToolInput, self._category_resolve),
            TOOL_CATEGORY_LIST: (CategoryListFields, self._category_list),
        }

    def dispatch(
        self,
        tool_name: str,
        args: Mapping[str, Any] | str,
        *,
        caller_agent_id: str,
    ) -> dict[str, Any]:
        """Run *tool_name* for *caller_agent_id* with *args* (a mapping or JSON object string).

        Any ``agent_id`` the model supplies is discarded; the caller is *caller_agent_id*.
        Invalid input returns an ``error`` result rather than raising, so the
        calling agent can correct the call and try again.
        """
        handler = self._handlers.get(tool_name)
        if handler is None:
            return _error("unknown_tool", f"no proactive tool named {tool_name!r}")
        try:
            payload = json.loads(args) if isinstance(args, str) else dict(args)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            return _error("invalid_json", str(exc))
        if not isinstance(payload, dict):
            return _error("invalid_arguments", "arguments must be a JSON object")
        payload.pop(_CALLER_FIELD, None)

        model, run = handler
        try:
            validated = model.model_validate(payload)
        except ValidationError as exc:
            return _error(
                "invalid_arguments",
                "arguments failed validation",
                errors=json.loads(exc.json(include_url=False)),
            )
        try:
            return run(validated, caller_agent_id)
        except KeyError as exc:
            return _error("not_found", f"no record for {exc.args[0]!r}")
        except ValueError as exc:
            return _error("invalid_request", str(exc))

    async def dispatch_async(
        self,
        tool_name: str,
        args: Mapping[str, Any] | str,
        *,
        caller_agent_id: str,
    ) -> dict[str, Any]:
        """Async variant of :meth:`dispatch` that offloads synchronous DB I/O to worker threads."""
        handler = self._handlers.get(tool_name)
        if handler is None:
            return _error("unknown_tool", f"no proactive tool named {tool_name!r}")
        try:
            payload = json.loads(args) if isinstance(args, str) else dict(args)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            return _error("invalid_json", str(exc))
        if not isinstance(payload, dict):
            return _error("invalid_arguments", "arguments must be a JSON object")
        payload.pop(_CALLER_FIELD, None)

        model, run = handler
        try:
            validated = model.model_validate(payload)
        except ValidationError as exc:
            return _error(
                "invalid_arguments",
                "arguments failed validation",
                errors=json.loads(exc.json(include_url=False)),
            )
        try:
            if tool_name == TOOL_LIVE_WATCH_START:
                assert isinstance(validated, LiveWatchStartFields)
                watch = await start_live_watch_async(
                    self._watches, caller_agent_id, validated, now=self._clock()
                )
                return {"watch": dump_record(watch)}
            if tool_name == TOOL_LIVE_WATCH_RESOLVE:
                assert isinstance(validated, _WatchResolveToolInput)
                watch, moved = await resolve_live_watch_async(
                    self._watches,
                    self._store,
                    agent_id=caller_agent_id,
                    watch_id=validated.watch_id,
                    state=validated.state,
                    resolution_summary=validated.resolution_summary,
                )
                return {"resolved": moved, "watch": dump_record(watch)}
            return await asyncio.to_thread(run, validated, caller_agent_id)
        except KeyError as exc:
            return _error("not_found", f"no record for {exc.args[0]!r}")
        except ValueError as exc:
            return _error("invalid_request", str(exc))

    def _report_outcome(self, args: _ReportOutcomeInput, agent_id: str) -> dict[str, Any]:
        now = self._clock()
        stored, notice_emitted = record_sweep_outcome(
            self._store, self._sink, agent_id, args, now=now
        )
        titles = tuple(self._goal_titles(agent_id))
        discoveries = [
            discovery_payload(
                self._discovery.discover(
                    agent_id=agent_id,
                    category_name=signal.category_name,
                    source=signal.source,
                    evidence_refs=signal.evidence_refs,
                    recurrence_count=signal.recurrence_count,
                    active_goal_titles=titles,
                    owner_user_id=self._owner,
                    now=now,
                )
            )
            for signal in args.categories_discovered
        ]
        return {
            "recorded": True,
            "outcome_id": stored.id,
            "run_id": stored.run_id,
            "notice_emitted": notice_emitted,
            "discoveries": discoveries,
        }

    def _watch_start(self, args: LiveWatchStartFields, agent_id: str) -> dict[str, Any]:
        watch = start_live_watch(self._watches, agent_id, args, now=self._clock())
        return {"watch": dump_record(watch)}

    def _watch_resolve(self, args: _WatchResolveToolInput, agent_id: str) -> dict[str, Any]:
        watch, moved = resolve_live_watch(
            self._watches,
            self._store,
            agent_id=agent_id,
            watch_id=args.watch_id,
            state=args.state,
            resolution_summary=args.resolution_summary,
        )
        return {"resolved": moved, "watch": dump_record(watch)}

    def _watch_list(self, args: LiveWatchListFields, agent_id: str) -> dict[str, Any]:
        watches = self._store.list_live_watches(
            agent_id=agent_id, goal_id=args.goal_id, state=args.state, limit=args.limit
        )
        return {"watches": [dump_record(w) for w in watches], "count": len(watches)}

    def _category_discover(self, args: CategoryDiscoverFields, agent_id: str) -> dict[str, Any]:
        result = self._discovery.discover(
            agent_id=agent_id,
            category_name=args.category_name,
            source=args.source,
            evidence_refs=args.evidence_refs,
            recurrence_count=args.recurrence_count,
            active_goal_titles=tuple(self._goal_titles(agent_id)),
            owner_user_id=self._owner,
            now=self._clock(),
        )
        return discovery_payload(result)

    def _category_resolve(self, args: _CategoryResolveToolInput, agent_id: str) -> dict[str, Any]:
        current = self._store.get_category_discovery(args.discovery_id)
        if current is None or current.agent_id != agent_id:
            raise KeyError(args.discovery_id)
        record = self._discovery.resolve(
            discovery_id=args.discovery_id,
            decision=args.decision,
            goal_title=args.goal_title,
            goal_description=args.goal_description,
            now=self._clock(),
        )
        return {"discovery": dump_record(record)}

    def _category_list(self, args: CategoryListFields, agent_id: str) -> dict[str, Any]:
        records = self._store.list_category_discoveries(
            agent_id=agent_id,
            state=None if args.state is None else CategoryDiscoveryState(args.state),
            limit=args.limit,
        )
        return {"discoveries": [dump_record(r) for r in records], "count": len(records)}


_TOOL_SPECS: tuple[tuple[str, str, type[BaseModel]], ...] = (
    (
        TOOL_REPORT_OUTCOME,
        "Report the typed result of a scheduled sweep run. Always call this at the end of "
        "a sweep instead of writing free-text outcome lines. Failures surface to the user "
        "as system notices; recurring categories start a read-only investigation.",
        _ReportOutcomeInput,
    ),
    (
        TOOL_LIVE_WATCH_START,
        "Start re-checking an active incident, rollout, ramp, or PR check at most every "
        "120 seconds until it resolves.",
        LiveWatchStartFields,
    ),
    (
        TOOL_LIVE_WATCH_RESOLVE,
        "Resolve or cancel a live watch once its target has settled.",
        _WatchResolveToolInput,
    ),
    (
        TOOL_LIVE_WATCH_LIST,
        "List the agent's live watches, optionally by goal or state.",
        LiveWatchListFields,
    ),
    (
        TOOL_CATEGORY_DISCOVER,
        "Record a newly noticed recurring category. Starts a safe read-only investigation "
        "and returns whether the user should be asked once about adopting it as a Goal.",
        CategoryDiscoverFields,
    ),
    (
        TOOL_CATEGORY_RESOLVE,
        "Record the user's answer to a category ask: adopt (creates a Goal), decline, or dismiss.",
        _CategoryResolveToolInput,
    ),
    (
        TOOL_CATEGORY_LIST,
        "List the agent's noticed categories, optionally by state.",
        CategoryListFields,
    ),
)


def _tool_schema(name: str, description: str, model: type[BaseModel]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": model.model_json_schema(),
        },
    }


PROACTIVE_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = tuple(
    _tool_schema(name, description, model) for name, description, model in _TOOL_SPECS
)

__all__ = [
    "MAX_OUTCOME_CATEGORIES",
    "MAX_OUTCOME_ITEMS",
    "PROACTIVE_TOOL_SCHEMAS",
    "CategoryDiscoverFields",
    "CategoryListFields",
    "CategoryResolveFields",
    "LiveWatchListFields",
    "LiveWatchResolveFields",
    "LiveWatchStartFields",
    "ProactiveToolDispatcher",
    "SweepOutcomeFields",
    "discovery_payload",
    "dump_record",
    "record_sweep_outcome",
    "resolve_live_watch",
    "start_live_watch",
]
