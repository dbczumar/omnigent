"""Adapter from sweep outcomes to typed system notices.

Notices are routed to the ``omni_system_notices`` surface and never create
board tickets or wake a coordinator. A failure is grouped by ``(agent, error
code)``, so one outage that touches many sources is one notice that lists them
all, never one notice per source.
"""

from __future__ import annotations

from typing import Protocol

from omnigent.omni_agents.proactive.models import (
    ProactiveSystemNotice,
    SweepErrorCode,
    SweepOutcomeRecord,
    SystemNoticeKind,
)
from omnigent.omni_agents.proactive.store import ProactiveStore

_KIND_BY_ERROR: dict[SweepErrorCode, SystemNoticeKind] = {
    SweepErrorCode.AUTH_REQUIRED: SystemNoticeKind.CONNECTOR_AUTH,
    SweepErrorCode.CONNECTOR_MISSING: SystemNoticeKind.SETUP_WARNING,
    SweepErrorCode.BUDGET_EXHAUSTED: SystemNoticeKind.BUDGET_PAUSED,
    SweepErrorCode.HOST_OFFLINE: SystemNoticeKind.HOST_OFFLINE,
}


class SystemNoticeSink(Protocol):
    """Where notices are surfaced. Implementations deduplicate by workspace and key."""

    def emit(self, notice: ProactiveSystemNotice) -> bool:
        """Surface *notice*. Return True if it is newly open, False if it was already open.

        An open notice with the same key is refreshed with the latest details
        rather than duplicated.
        """
        ...


class InMemorySystemNoticeSink:
    """A sink that keeps notices in process memory, for tests and local wiring."""

    def __init__(self) -> None:
        self._notices: dict[tuple[int, str], ProactiveSystemNotice] = {}

    def emit(self, notice: ProactiveSystemNotice) -> bool:
        key = (notice.workspace_id, notice.dedupe_key)
        is_new = key not in self._notices
        self._notices[key] = notice
        return is_new

    def list_notices(self, *, agent_id: str | None = None) -> list[ProactiveSystemNotice]:
        """Return the surfaced notices, optionally only those for *agent_id*."""
        return [n for n in self._notices.values() if agent_id is None or n.agent_id == agent_id]

    def resolve(self, dedupe_key: str, *, workspace_id: int = 0) -> bool:
        """Clear a notice once its cause is fixed, so a recurrence surfaces again."""
        return self._notices.pop((workspace_id, dedupe_key), None) is not None


class PersistentSystemNoticeSink:
    """A sink that stores notices through ``ProactiveStore`` so they survive restarts."""

    def __init__(self, store: ProactiveStore) -> None:
        self._store = store

    def emit(self, notice: ProactiveSystemNotice) -> bool:
        _, opened = self._store.upsert_notice(notice)
        return opened


def error_code_to_notice_kind(code: SweepErrorCode) -> SystemNoticeKind:
    """Map a sweep error to the notice kind shown to the user."""
    return _KIND_BY_ERROR.get(code, SystemNoticeKind.AUTOMATION_ERROR)


def emit_sweep_error_notice(
    sink: SystemNoticeSink, outcome: SweepOutcomeRecord, *, action_url: str | None = None
) -> ProactiveSystemNotice | None:
    """Surface one deduplicated notice per failing error code for a sweep outcome.

    Every failed source that shares an error code, plus the run-level code if any,
    lands in a single notice whose ``details["sources"]`` is the sorted list of
    affected sources. The dedupe key is ``sweep:{agent_id}:{error_code}``, so a sweep
    that keeps failing the same way keeps one open notice, and a recurrence after
    resolution reopens it.

    :return: The first notice that *sink* reports as newly open, or None if none were.
    """
    sources_by_code: dict[SweepErrorCode, set[str]] = {}
    for failed in outcome.sources_failed:
        sources_by_code.setdefault(failed.error_code, set()).add(failed.source)
    if outcome.error_code is not None:
        sources_by_code.setdefault(outcome.error_code, set())

    first_new: ProactiveSystemNotice | None = None
    for code in sorted(sources_by_code, key=lambda c: c.value):
        notice = _grouped_notice(outcome, code, sorted(sources_by_code[code]), action_url)
        if sink.emit(notice) and first_new is None:
            first_new = notice
    return first_new


def _grouped_notice(
    outcome: SweepOutcomeRecord,
    code: SweepErrorCode,
    sources: list[str],
    action_url: str | None,
) -> ProactiveSystemNotice:
    if outcome.error_code is code and outcome.summary:
        detail = outcome.summary
    elif sources:
        detail = f"Sources that failed with {code.value}: {', '.join(sources)}."
    else:
        detail = f"The sweep failed with {code.value}."
    return ProactiveSystemNotice(
        dedupe_key=f"sweep:{outcome.agent_id}:{code.value}",
        kind=error_code_to_notice_kind(code),
        agent_id=outcome.agent_id,
        workspace_id=outcome.workspace_id,
        title=f"Scheduled sweep failed: {code.value}",
        detail=detail,
        details={"sources": sources},
        action_url=action_url,
        error_code=code,
        created_at=outcome.recorded_at,
    )
