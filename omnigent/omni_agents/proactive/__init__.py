"""Typed proactive automation: sweep outcomes, live watches, category discovery, and notices.

Importing this package never imports FastAPI or ``omnigent.server``. The REST
router and the server mount are loaded on first attribute access, so a consumer
that only needs the records, the store, or the tools does not pay for the server.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from omnigent.omni_agents.proactive.category_discovery import (
    CategoryDiscoveryEngine,
    CategoryDiscoveryResult,
    GoalAdopter,
    ReadOnlyInvestigationLauncher,
    build_one_line_ask,
)
from omnigent.omni_agents.proactive.domain_scope import (
    MAX_ACTIVE_SWEEP_CADENCE_SECONDS,
    MAX_EVENT_CADENCE_SECONDS,
    DomainScopeViolationError,
    GoalSweepLinkStore,
    SourceValidationResult,
    normalize_source_id,
    pause_sweeps_for_goal,
    resume_sweeps_for_goal,
    source_refusal,
    validate_sweep_cadence,
    validate_sweep_sources,
)
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager, WatchCheckResult
from omnigent.omni_agents.proactive.models import (
    AgentShape,
    CategoryDiscoveryRecord,
    CategoryDiscoveryState,
    DiscoveredCategorySignal,
    DomainScopeConfig,
    LiveWatchKind,
    LiveWatchRecord,
    LiveWatchState,
    ProactiveSystemNotice,
    SourceReadError,
    StoredSystemNotice,
    SweepErrorCode,
    SweepOutcomeRecord,
    SweepState,
    SystemNoticeKind,
    normalize_category_key,
    parse_sweep_state,
)
from omnigent.omni_agents.proactive.notices import (
    InMemorySystemNoticeSink,
    PersistentSystemNoticeSink,
    SystemNoticeSink,
    emit_sweep_error_notice,
    error_code_to_notice_kind,
)
from omnigent.omni_agents.proactive.resilience import (
    InterruptedRun,
    RecoveryAction,
    SweepCandidate,
    SweepResilienceCoordinator,
)
from omnigent.omni_agents.proactive.skill import (
    PROACTIVE_WORK_SKILL_NAME,
    PROACTIVE_WORK_SKILL_TEXT,
)
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.omni_agents.proactive.tools import (
    PROACTIVE_TOOL_SCHEMAS,
    ProactiveToolDispatcher,
    SweepOutcomeFields,
    discovery_payload,
    record_sweep_outcome,
    resolve_live_watch,
    start_live_watch,
)

# Loaded on first access: these modules import FastAPI and the server.
_LAZY_EXPORTS: dict[str, str] = {
    "DomainScopeBody": "omnigent.omni_agents.proactive.routes",
    "AgentAuthorizer": "omnigent.omni_agents.proactive.routes",
    "create_proactive_router": "omnigent.omni_agents.proactive.routes",
    "mount_proactive": "omnigent.omni_agents.proactive.server_wiring",
    "rehydrate_proactive_watches": "omnigent.omni_agents.proactive.server_wiring",
    "stop_proactive_watches": "omnigent.omni_agents.proactive.server_wiring",
}

if TYPE_CHECKING:
    from omnigent.omni_agents.proactive.routes import (
        AgentAuthorizer,
        DomainScopeBody,
        create_proactive_router,
    )
    from omnigent.omni_agents.proactive.server_wiring import (
        mount_proactive,
        rehydrate_proactive_watches,
        stop_proactive_watches,
    )


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value


__all__ = [
    "MAX_ACTIVE_SWEEP_CADENCE_SECONDS",
    "MAX_EVENT_CADENCE_SECONDS",
    "PROACTIVE_TOOL_SCHEMAS",
    "PROACTIVE_WORK_SKILL_NAME",
    "PROACTIVE_WORK_SKILL_TEXT",
    "AgentAuthorizer",
    "AgentShape",
    "CategoryDiscoveryEngine",
    "CategoryDiscoveryRecord",
    "CategoryDiscoveryResult",
    "CategoryDiscoveryState",
    "DiscoveredCategorySignal",
    "DomainScopeBody",
    "DomainScopeConfig",
    "DomainScopeViolationError",
    "GoalAdopter",
    "GoalSweepLinkStore",
    "InMemorySystemNoticeSink",
    "InterruptedRun",
    "LiveWatchKind",
    "LiveWatchManager",
    "LiveWatchRecord",
    "LiveWatchState",
    "PersistentSystemNoticeSink",
    "ProactiveStore",
    "ProactiveSystemNotice",
    "ProactiveToolDispatcher",
    "ReadOnlyInvestigationLauncher",
    "RecoveryAction",
    "SourceReadError",
    "SourceValidationResult",
    "StoredSystemNotice",
    "SweepCandidate",
    "SweepErrorCode",
    "SweepOutcomeFields",
    "SweepOutcomeRecord",
    "SweepResilienceCoordinator",
    "SweepState",
    "SystemNoticeKind",
    "SystemNoticeSink",
    "WatchCheckResult",
    "build_one_line_ask",
    "create_proactive_router",
    "discovery_payload",
    "emit_sweep_error_notice",
    "error_code_to_notice_kind",
    "mount_proactive",
    "normalize_category_key",
    "normalize_source_id",
    "parse_sweep_state",
    "pause_sweeps_for_goal",
    "record_sweep_outcome",
    "rehydrate_proactive_watches",
    "resolve_live_watch",
    "resume_sweeps_for_goal",
    "source_refusal",
    "start_live_watch",
    "stop_proactive_watches",
    "validate_sweep_cadence",
    "validate_sweep_sources",
]
