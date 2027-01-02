"""Restart-resilient recovery for scheduled sweeps: catch-up, retries, and host failover.

The coordinator is a pure planner over typed inputs. It never parses prose and never
sleeps. Callers supply the current time, the sweeps and interrupted runs they know
about, and the hosts that are online; dispatch is injected as async callables. Each
pass returns the actions it took, so the outcome is easy to record and to test.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal

from pydantic import BaseModel

from omnigent.omni_agents.proactive.domain_scope import SWEEP_STATE_ACTIVE
from omnigent.omni_agents.proactive.models import (
    ProactiveSystemNotice,
    SweepErrorCode,
    SystemNoticeKind,
)
from omnigent.omni_agents.proactive.notices import SystemNoticeSink

logger = logging.getLogger(__name__)

DEFAULT_CATCHUP_WINDOW_SECONDS = 2 * 3600
MAX_INTERRUPTED_RETRIES = 2
_MAX_ERROR_DETAIL_CHARS = 500


class SweepCandidate(BaseModel, frozen=True):
    """A standing sweep that may have missed ticks while the server was down."""

    scheduled_task_id: str
    agent_id: str
    workspace_id: int = 0
    goal_id: str | None = None
    host_id: str | None = None
    next_run_at: int
    interval_seconds: int
    state: str = SWEEP_STATE_ACTIVE


class InterruptedRun(BaseModel, frozen=True):
    """A sweep run that was cut off before it reported an outcome."""

    run_id: str
    scheduled_task_id: str
    agent_id: str
    workspace_id: int = 0
    host_id: str | None = None
    retry_count: int = 0
    started_at: int


class RecoveryAction(BaseModel, frozen=True):
    """One decision the coordinator made during a recovery pass."""

    kind: Literal[
        "catchup_missed",
        "retry_interrupted",
        "failover_host",
        "host_offline_notice",
        "skipped_outside_window",
        "skipped_retry_cap",
    ]
    scheduled_task_id: str
    agent_id: str
    target_host_id: str | None = None
    missed_ticks_coalesced: int = 0
    run_id: str | None = None


DispatchCatchup = Callable[[str, str], Awaitable[bool]]
DispatchRetry = Callable[[InterruptedRun, str], Awaitable[bool]]


class SweepResilienceCoordinator:
    """Plans catch-up and retry dispatches for sweeps after a restart or reconnect."""

    async def recover_on_startup_or_reconnect(
        self,
        *,
        sweeps: Sequence[SweepCandidate],
        interrupted_runs: Sequence[InterruptedRun],
        online_host_ids: Sequence[str],
        now: int,
        dispatch_catchup: DispatchCatchup,
        dispatch_retry: DispatchRetry,
        notice_sink: SystemNoticeSink | None = None,
        catchup_window_seconds: int = DEFAULT_CATCHUP_WINDOW_SECONDS,
        max_retries: int = MAX_INTERRUPTED_RETRIES,
    ) -> list[RecoveryAction]:
        """Retry interrupted runs, then catch up missed sweep ticks.

        Interrupted runs go first. A task retried in this pass is not also caught up,
        so one sweep never dispatches twice. Each missed window coalesces into a single
        catch-up dispatch, so a long outage does not replay every tick. Ticks older than
        *catchup_window_seconds* are skipped rather than replayed.

        ``dispatch_retry`` receives the run with ``retry_count`` already incremented, so
        the caller can persist the attempt. A dispatch that raises counts as failed.

        :return: The actions that were dispatched or deliberately skipped, in order.
        """
        planner = _Pass(
            online=_unique_online(online_host_ids),
            now=now,
            notice_sink=notice_sink,
        )
        for run in interrupted_runs:
            await planner.retry_interrupted(run, dispatch_retry, max_retries)
        for sweep in sweeps:
            await planner.catch_up(sweep, dispatch_catchup, catchup_window_seconds)
        return planner.actions


class _Pass:
    """Mutable state for one recovery pass. Not reused across passes."""

    def __init__(
        self, *, online: tuple[str, ...], now: int, notice_sink: SystemNoticeSink | None
    ) -> None:
        self._online = online
        self._now = now
        self._sink = notice_sink
        self.actions: list[RecoveryAction] = []
        self._retried_tasks: set[str] = set()
        self._caught_up_tasks: set[str] = set()
        self._notified: set[str] = set()

    async def retry_interrupted(
        self, run: InterruptedRun, dispatch: DispatchRetry, max_retries: int
    ) -> None:
        if run.scheduled_task_id in self._retried_tasks:
            return
        if run.retry_count >= max_retries:
            await self._notify_once(
                dedupe_key=f"retry_cap:{run.workspace_id}:{run.scheduled_task_id}",
                kind=SystemNoticeKind.AUTOMATION_ERROR,
                error_code=SweepErrorCode.EXECUTION_FAILED,
                title="Sweep gave up after repeated interruptions",
                detail=f"Run {run.run_id} was interrupted {run.retry_count} times.",
                workspace_id=run.workspace_id,
                agent_id=run.agent_id,
            )
            self.actions.append(
                RecoveryAction(
                    kind="skipped_retry_cap",
                    scheduled_task_id=run.scheduled_task_id,
                    agent_id=run.agent_id,
                    run_id=run.run_id,
                )
            )
            return

        target = _pick_host(run.host_id, self._online)
        if target is None:
            await self._no_host(run.workspace_id, run.agent_id, run.scheduled_task_id)
            return
        attempt = run.model_copy(update={"retry_count": run.retry_count + 1})
        if not await _dispatched(dispatch, attempt, target):
            return
        self._retried_tasks.add(run.scheduled_task_id)
        self.actions.append(
            RecoveryAction(
                kind="retry_interrupted",
                scheduled_task_id=run.scheduled_task_id,
                agent_id=run.agent_id,
                target_host_id=target,
                run_id=run.run_id,
            )
        )

    async def catch_up(
        self,
        sweep: SweepCandidate,
        dispatch: DispatchCatchup,
        catchup_window_seconds: int,
    ) -> None:
        if sweep.state != SWEEP_STATE_ACTIVE or sweep.next_run_at > self._now:
            return
        if sweep.scheduled_task_id in self._retried_tasks | self._caught_up_tasks:
            return

        lateness = self._now - sweep.next_run_at
        if lateness > catchup_window_seconds:
            self.actions.append(
                RecoveryAction(
                    kind="skipped_outside_window",
                    scheduled_task_id=sweep.scheduled_task_id,
                    agent_id=sweep.agent_id,
                )
            )
            return

        target = _pick_host(sweep.host_id, self._online)
        if target is None:
            await self._no_host(sweep.workspace_id, sweep.agent_id, sweep.scheduled_task_id)
            return
        missed = max(1, (lateness // max(1, sweep.interval_seconds)) + 1)
        if not await _dispatched(dispatch, sweep.scheduled_task_id, target):
            return
        self._caught_up_tasks.add(sweep.scheduled_task_id)
        failed_over = sweep.host_id is not None and target != sweep.host_id
        self.actions.append(
            RecoveryAction(
                kind="failover_host" if failed_over else "catchup_missed",
                scheduled_task_id=sweep.scheduled_task_id,
                agent_id=sweep.agent_id,
                target_host_id=target,
                missed_ticks_coalesced=missed,
            )
        )

    async def _no_host(self, workspace_id: int, agent_id: str, scheduled_task_id: str) -> None:
        """Record one host-offline notice per workspace and agent, however many were blocked."""
        key = f"host_offline:{workspace_id}:{agent_id}"
        if key in self._notified:
            return
        await self._notify_once(
            dedupe_key=key,
            kind=SystemNoticeKind.HOST_OFFLINE,
            error_code=SweepErrorCode.HOST_OFFLINE,
            title="No online host can run scheduled sweeps",
            detail="Sweeps for this agent are paused until a host comes back online.",
            workspace_id=workspace_id,
            agent_id=agent_id,
        )
        self.actions.append(
            RecoveryAction(
                kind="host_offline_notice",
                scheduled_task_id=scheduled_task_id,
                agent_id=agent_id,
            )
        )

    async def _notify_once(
        self,
        *,
        dedupe_key: str,
        kind: SystemNoticeKind,
        error_code: SweepErrorCode,
        title: str,
        detail: str,
        workspace_id: int,
        agent_id: str,
    ) -> None:
        if dedupe_key in self._notified:
            return
        self._notified.add(dedupe_key)
        if self._sink is None:
            return
        # A persistent sink writes to the store, so emit off the event loop.
        await asyncio.to_thread(
            self._sink.emit,
            ProactiveSystemNotice(
                dedupe_key=dedupe_key,
                kind=kind,
                agent_id=agent_id,
                workspace_id=workspace_id,
                title=title,
                detail=detail,
                error_code=error_code,
                created_at=self._now,
            ),
        )


async def _dispatched(dispatch: Callable[..., Awaitable[bool]], *args: object) -> bool:
    try:
        return bool(await dispatch(*args))
    except Exception:  # noqa: BLE001 -- one failed dispatch must not abort the recovery pass
        return False


def _pick_host(preferred: str | None, online: tuple[str, ...]) -> str | None:
    """Return *preferred* if it is back online, else the first online host, else None."""
    if preferred is not None and preferred in online:
        return preferred
    return online[0] if online else None


def _unique_online(host_ids: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(h for h in host_ids if h))
