"""Domain scoping for proactive sweeps: which sources an agent may read, and how often.

Personal sources (mail, calendar, direct messages) attach only through an explicit
personal chief-of-staff scope. Specialized agents never inherit them, so a sweep
cannot carry a user's personal channels into a team agent.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Literal, Protocol

from pydantic import BaseModel

from omnigent.omni_agents.proactive.models import (
    PERSONAL_SOURCE_IDS,
    AgentShape,
    DomainScopeConfig,
    ProactiveSystemNotice,
    SweepErrorCode,
    SystemNoticeKind,
    normalize_source_id,
)
from omnigent.omni_agents.proactive.notices import SystemNoticeSink

# Events must be noticed within two minutes; sweeps run at least every fifteen.
MAX_EVENT_CADENCE_SECONDS = 120
MAX_ACTIVE_SWEEP_CADENCE_SECONDS = 900
DEFAULT_ACTIVE_SWEEP_RRULE = "FREQ=MINUTELY;INTERVAL=15"
DEFAULT_EVENT_POLL_SECONDS = 60

SWEEP_STATE_ACTIVE = "active"
# Distinct from a user's own pause so that resuming a Goal never un-pauses a sweep
# the user stopped on purpose.
SWEEP_STATE_PAUSED_BY_GOAL = "paused_by_goal"

DomainScopeErrorCode = Literal[
    "personal_source_disallowed",
    "source_not_in_domain",
    "cadence_too_slow",
    "source_disconnected",
]


class DomainScopeViolationError(ValueError):
    """A sweep or event automation that the domain scope or cadence limits refuse."""

    def __init__(self, code: DomainScopeErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class SourceValidationResult(BaseModel, frozen=True):
    """Which requested sources a sweep may read, and which it cannot."""

    accepted_sources: tuple[str, ...] = ()
    rejected_sources: tuple[str, ...] = ()
    disconnected_sources: tuple[str, ...] = ()


class GoalSweepLinkStore(Protocol):
    """Reads and sets the state of standing sweeps linked to a Goal."""

    def list_sweep_task_ids_for_goal(self, goal_id: str) -> Sequence[str]:
        """Return the scheduled-task ids of every sweep scoped to *goal_id*."""
        ...

    def get_sweep_states(self, scheduled_task_ids: Sequence[str]) -> Mapping[str, str | None]:
        """Return states keyed by scheduled-task id in a single batch read."""
        ...

    def set_sweep_states(self, scheduled_task_ids: Sequence[str], state: str) -> None:
        """Set the state of every id in *scheduled_task_ids* in a single batch update."""
        ...


def source_refusal(scope: DomainScopeConfig, source: str) -> DomainScopeErrorCode | None:
    """Return why the normalized *source* is outside *scope*, or None if it may be swept.

    Specialized shapes default-deny: with no ``allowed_sources`` nothing is swept, and
    a personal source is refused whatever the allowlist says.
    """
    allowed = frozenset(normalize_source_id(s) for s in scope.allowed_sources)
    if scope.shape is AgentShape.PERSONAL_CHIEF_OF_STAFF:
        if not allowed and not scope.explicit_personal_sources:
            return None
        permitted = allowed | frozenset(
            normalize_source_id(s) for s in scope.explicit_personal_sources
        )
        return None if source in permitted else "source_not_in_domain"
    if source in PERSONAL_SOURCE_IDS:
        return "personal_source_disallowed"
    if source not in allowed:
        return "source_not_in_domain"
    return None


def validate_sweep_sources(
    scope: DomainScopeConfig,
    requested_sources: Sequence[str],
    *,
    connected_sources: Collection[str] | None = None,
    notice_sink: SystemNoticeSink | None = None,
    now: int | None = None,
    clock: Callable[[], float] = time.time,
) -> SourceValidationResult:
    """Split *requested_sources* into accepted, rejected, and disconnected sources.

    A source that is in scope but not connected is not silently dropped: it is
    reported in ``disconnected_sources`` and, when *notice_sink* is given, surfaces
    as one ``CONNECTOR_AUTH`` notice for the agent that lists every disconnected source.

    :param now: Notice timestamp in epoch seconds. Overrides *clock* when given.
    :param clock: Supplies the timestamp when *now* is not given. Injectable for tests.
    """
    accepted: list[str] = []
    rejected: list[str] = []
    for raw in requested_sources:
        source = normalize_source_id(raw)
        if source and source_refusal(scope, source) is None:
            accepted.append(source)
        else:
            rejected.append(source)

    if connected_sources is None:
        return SourceValidationResult(
            accepted_sources=_unique(accepted), rejected_sources=_unique(rejected)
        )

    connected = frozenset(normalize_source_id(s) for s in connected_sources)
    live = _unique(s for s in accepted if s in connected)
    disconnected = _unique(s for s in accepted if s not in connected)
    if notice_sink is not None and disconnected:
        created_at = int(clock()) if now is None else now
        notice_sink.emit(_connector_notice(scope, disconnected, created_at))
    return SourceValidationResult(
        accepted_sources=live,
        rejected_sources=_unique(rejected),
        disconnected_sources=disconnected,
    )


def validate_sweep_cadence(
    *, is_event: bool, interval_seconds: int, allow_digest: bool = False
) -> None:
    """Refuse cadences too slow to keep a watch current.

    :raises ValueError: If *interval_seconds* is not positive.
    :raises DomainScopeViolationError: With code ``cadence_too_slow`` when an event
        exceeds two minutes, or a sweep exceeds fifteen minutes and is not a digest.
    """
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    if is_event and interval_seconds > MAX_EVENT_CADENCE_SECONDS:
        raise DomainScopeViolationError(
            "cadence_too_slow",
            f"event automations run at most every {MAX_EVENT_CADENCE_SECONDS}s",
        )
    if not is_event and not allow_digest and interval_seconds > MAX_ACTIVE_SWEEP_CADENCE_SECONDS:
        raise DomainScopeViolationError(
            "cadence_too_slow",
            f"active sweeps run at most every {MAX_ACTIVE_SWEEP_CADENCE_SECONDS}s "
            "unless they are digests",
        )


def pause_sweeps_for_goal(goal_id: str, *, links: GoalSweepLinkStore) -> tuple[str, ...]:
    """Pause every active sweep scoped to *goal_id*; return the ids that were paused.

    Sweeps already paused by a user are left as they are.
    """
    return _move_goal_sweeps(
        goal_id,
        links,
        from_state=SWEEP_STATE_ACTIVE,
        to_state=SWEEP_STATE_PAUSED_BY_GOAL,
    )


def resume_sweeps_for_goal(goal_id: str, *, links: GoalSweepLinkStore) -> tuple[str, ...]:
    """Resume the sweeps that a Goal pause stopped; return the ids that were resumed."""
    return _move_goal_sweeps(
        goal_id,
        links,
        from_state=SWEEP_STATE_PAUSED_BY_GOAL,
        to_state=SWEEP_STATE_ACTIVE,
    )


def _move_goal_sweeps(
    goal_id: str, links: GoalSweepLinkStore, *, from_state: str, to_state: str
) -> tuple[str, ...]:
    task_ids = _unique(links.list_sweep_task_ids_for_goal(goal_id))
    if not task_ids:
        return ()
    states = links.get_sweep_states(task_ids)
    moved = tuple(task_id for task_id in task_ids if states.get(task_id) == from_state)
    if moved:
        links.set_sweep_states(moved, to_state)
    return moved


def _connector_notice(
    scope: DomainScopeConfig, sources: Sequence[str], created_at: int
) -> ProactiveSystemNotice:
    """One notice per agent, listing every disconnected source, however many there are."""
    ordered = sorted(sources)
    listed = ", ".join(ordered)
    return ProactiveSystemNotice(
        dedupe_key=f"connector_auth:{scope.agent_id}",
        kind=SystemNoticeKind.CONNECTOR_AUTH,
        agent_id=scope.agent_id,
        workspace_id=scope.workspace_id,
        title=f"{len(ordered)} sweep source(s) disconnected",
        detail=(
            f"Reconnect these sources so sweeps can read them: {listed}. "
            "Sweeps skip them until then."
        ),
        details={"sources": ordered},
        error_code=SweepErrorCode.AUTH_REQUIRED,
        created_at=created_at,
    )


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))
