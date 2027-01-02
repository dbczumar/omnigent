"""Event-driven watches on live incidents, rollouts, and ramps.

Each active watch holds one armed timer. A tick re-checks the target, then either
resolves, expires, or re-arms. No loop blocks or sleeps: timers are armed through an
injectable ``schedule_call`` seam, the same shape the scheduler uses, so tests drive
ticks directly and a server restart re-arms from the store via
``rehydrate_active_watches``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel

from omnigent.omni_agents.proactive.models import (
    LiveWatchRecord,
    LiveWatchState,
    ProactiveSystemNotice,
    SweepErrorCode,
    SystemNoticeKind,
)
from omnigent.omni_agents.proactive.notices import SystemNoticeSink, error_code_to_notice_kind
from omnigent.omni_agents.proactive.store import ProactiveStore

# Rehydration reads every active watch on restart; the store caps each read.
_REHYDRATE_LIMIT = 10_000

# Strong references to in-flight tick coroutines. ``loop.create_task`` only holds a
# weak reference, so a tick could be garbage-collected mid-flight without this.
# custom-lint: disable-next=workspace-scoped-cache -- set of Task objects
_PENDING_TICKS: set[Any] = set()


class WatchCheckResult(BaseModel, frozen=True):
    """What one check of a watched target found."""

    resolved: bool = False
    summary: str = ""
    error_code: SweepErrorCode | None = None


WatchCheckCallback = Callable[[LiveWatchRecord], Awaitable[WatchCheckResult]]


class LiveWatchManager:
    """Arms, ticks, and retires live watches against a ``ProactiveStore``."""

    def __init__(
        self,
        store: ProactiveStore,
        *,
        on_check: WatchCheckCallback,
        notice_sink: SystemNoticeSink | None = None,
        now: Callable[[], float] = time.time,
        schedule_call: Callable[[float, Callable[[], Any]], Any] | None = None,
        cancel_call: Callable[[Any], None] | None = None,
    ) -> None:
        """Bind the manager to *store*.

        :param on_check: Checks one watch's target and reports the result.
        :param notice_sink: Receives deduplicated notices for expiry and check errors.
        :param now: Returns epoch seconds. Injectable for tests.
        :param schedule_call: Arms a timer ``(delay_s, factory) -> handle``; the factory
            returns a coroutine run when the timer fires.
        :param cancel_call: Cancels a handle returned by ``schedule_call``.
        """
        self._store = store
        self._on_check = on_check
        self._notice_sink = notice_sink
        self._now = now
        self._schedule_call = schedule_call or _default_schedule_call
        self._cancel_call = cancel_call or _default_cancel_call
        self._handles: dict[str, Any] = {}
        # Serializes a tick's store-then-arm section with an async resolve or cancel, so a
        # settle landing during the tick's thread hops cannot be followed by a re-arm.
        self._settle_locks: dict[str, asyncio.Lock] = {}

    def start_watch(self, record: LiveWatchRecord) -> LiveWatchRecord:
        """Persist *record* and arm its first check."""
        self._store.create_live_watch(record)
        self._arm(record.id, record.check_interval_seconds)
        return record

    async def start_watch_async(self, record: LiveWatchRecord) -> LiveWatchRecord:
        """Persist *record* off the event loop and arm its first check on the loop."""
        await asyncio.to_thread(self._store.create_live_watch, record)
        self._arm(record.id, record.check_interval_seconds)
        return record

    def resolve_watch(self, watch_id: str, summary: str) -> bool:
        """Stop the watch's timer and mark it resolved. Returns False if it was not active."""
        self._disarm(watch_id)
        return self._store.transition_live_watch(
            watch_id, LiveWatchState.RESOLVED, resolution_summary=summary
        )

    async def resolve_watch_async(self, watch_id: str, summary: str) -> bool:
        """Stop the watch's timer on the loop and mark it resolved off the loop."""
        return await self._settle_async(watch_id, LiveWatchState.RESOLVED, summary)

    def cancel_watch(self, watch_id: str, reason: str = "") -> bool:
        """Stop the watch's timer and mark it canceled. Returns False if it was not active."""
        self._disarm(watch_id)
        return self._store.transition_live_watch(
            watch_id, LiveWatchState.CANCELED, resolution_summary=reason or None
        )

    async def cancel_watch_async(self, watch_id: str, reason: str = "") -> bool:
        """Stop the watch's timer on the loop and mark it canceled off the loop."""
        return await self._settle_async(watch_id, LiveWatchState.CANCELED, reason or None)

    async def _settle_async(
        self, watch_id: str, state: LiveWatchState, summary: str | None
    ) -> bool:
        async with self._settle_lock(watch_id):
            self._disarm(watch_id)
            moved = await asyncio.to_thread(
                self._store.transition_live_watch, watch_id, state, resolution_summary=summary
            )
        if moved:
            self._settle_locks.pop(watch_id, None)
        return moved

    def _settle_lock(self, watch_id: str) -> asyncio.Lock:
        return self._settle_locks.setdefault(watch_id, asyncio.Lock())

    def rehydrate_active_watches(self, agent_id: str | None = None) -> int:
        """Re-arm every active watch after a restart, expiring the ones past their TTL.

        Timers do not survive a process exit, so this is the only way an active watch
        is checked again. Returns the number of watches re-armed.
        """
        rearmed = 0
        now = int(self._now())
        for watch in self._store.list_live_watches(
            agent_id=agent_id, state=LiveWatchState.ACTIVE, limit=_REHYDRATE_LIMIT
        ):
            if self._is_expired(watch, now):
                self._expire(watch, now)
                continue
            self._arm(watch.id, watch.check_interval_seconds)
            rearmed += 1
        return rearmed

    @property
    def armed_watch_ids(self) -> frozenset[str]:
        """Ids of the watches whose next check is currently armed."""
        return frozenset(self._handles)

    def update_watch(
        self,
        watch_id: str,
        *,
        title: str | None = None,
        target_ref: str | None = None,
        check_interval_seconds: int | None = None,
    ) -> LiveWatchRecord | None:
        """Update editable scope/cadence fields on an active watch and re-arm if needed."""
        updated = self._store.update_live_watch(
            watch_id,
            title=title,
            target_ref=target_ref,
            check_interval_seconds=check_interval_seconds,
        )
        if updated is not None and check_interval_seconds is not None:
            self._arm(updated.id, updated.check_interval_seconds)
        return updated

    async def update_watch_async(
        self,
        watch_id: str,
        *,
        title: str | None = None,
        target_ref: str | None = None,
        check_interval_seconds: int | None = None,
    ) -> LiveWatchRecord | None:
        """Update editable fields off the event loop and re-arm the timer on the loop."""
        # Held so a settle cannot commit between this update and its re-arm.
        async with self._settle_lock(watch_id):
            updated = await asyncio.to_thread(
                self._store.update_live_watch,
                watch_id,
                title=title,
                target_ref=target_ref,
                check_interval_seconds=check_interval_seconds,
            )
            if updated is not None and check_interval_seconds is not None:
                self._arm(updated.id, updated.check_interval_seconds)
        return updated

    def stop(self) -> None:
        """Cancel every armed timer. Watches stay active in the store."""
        for handle in self._handles.values():
            self._cancel_call(handle)
        self._handles.clear()

    def _arm(self, watch_id: str, delay_seconds: int) -> None:
        self._disarm(watch_id)
        self._handles[watch_id] = self._schedule_call(
            float(delay_seconds), lambda: self._tick(watch_id)
        )

    def _disarm(self, watch_id: str) -> None:
        handle = self._handles.pop(watch_id, None)
        if handle is not None:
            self._cancel_call(handle)

    async def _tick(self, watch_id: str) -> None:
        """Check one watch. Never raises: a failing check is reported and re-armed."""
        self._handles.pop(watch_id, None)
        watch = await asyncio.to_thread(self._store.get_live_watch, watch_id)
        if watch is None or watch.state is not LiveWatchState.ACTIVE:
            return
        now = int(self._now())
        if self._is_expired(watch, now):
            async with self._settle_lock(watch_id):
                self._disarm(watch.id)
                await asyncio.to_thread(self._persist_expiry, watch, now)
            self._settle_locks.pop(watch_id, None)
            return

        try:
            result = await self._on_check(watch)
        except Exception as exc:  # noqa: BLE001 -- a broken check must not kill the watch loop
            result = WatchCheckResult(
                error_code=SweepErrorCode.EXECUTION_FAILED, summary=str(exc)[:500]
            )

        async with self._settle_lock(watch_id):
            await self._finish_tick(watch, result, now)

    async def _finish_tick(
        self, watch: LiveWatchRecord, result: WatchCheckResult, now: int
    ) -> None:
        # The check awaited, so a resolve or cancel may have landed in the meantime.
        # Re-read before touching the timer: arming a watch that has left ACTIVE would
        # leave a zombie tick. Holding the settle lock keeps a new settle out until armed.
        watch_id = watch.id
        current = await asyncio.to_thread(self._store.get_live_watch, watch_id)
        if current is None or current.state is not LiveWatchState.ACTIVE:
            self._settle_locks.pop(watch_id, None)
            return
        await asyncio.to_thread(self._store.record_live_watch_check, watch_id, now)

        if result.resolved:
            await asyncio.to_thread(
                self._store.transition_live_watch,
                watch_id,
                LiveWatchState.RESOLVED,
                resolution_summary=result.summary,
                resolved_at=now,
            )
            self._settle_locks.pop(watch_id, None)
            return
        if result.error_code is not None:
            await asyncio.to_thread(
                self._emit,
                current,
                dedupe_key=f"live_watch_error:{watch_id}:{result.error_code.value}",
                kind=error_code_to_notice_kind(result.error_code),
                title=f"Watch check failed: {current.title}",
                detail=result.summary,
                error_code=result.error_code,
                created_at=now,
            )
        # Use the re-read cadence so a PATCH that landed during the check is kept.
        self._arm(watch_id, current.check_interval_seconds)

    def _expire(self, watch: LiveWatchRecord, now: int) -> None:
        self._disarm(watch.id)
        self._persist_expiry(watch, now)

    def _persist_expiry(self, watch: LiveWatchRecord, now: int) -> None:
        expired = self._store.transition_live_watch(
            watch.id,
            LiveWatchState.EXPIRED,
            resolution_summary="ttl elapsed before the target resolved",
            resolved_at=now,
        )
        # A resolve or cancel that committed first wins; do not report it as expired.
        if not expired:
            return
        self._emit(
            watch,
            dedupe_key=f"live_watch_expired:{watch.id}",
            kind=SystemNoticeKind.AUTOMATION_ERROR,
            title=f"Watch expired: {watch.title}",
            detail="The watch ran out of time before its target resolved.",
            error_code=SweepErrorCode.TIMEOUT,
            created_at=now,
        )

    def _emit(
        self,
        watch: LiveWatchRecord,
        *,
        dedupe_key: str,
        kind: SystemNoticeKind,
        title: str,
        detail: str,
        error_code: SweepErrorCode,
        created_at: int,
    ) -> None:
        if self._notice_sink is None:
            return
        self._notice_sink.emit(
            ProactiveSystemNotice(
                dedupe_key=dedupe_key,
                kind=kind,
                agent_id=watch.agent_id,
                workspace_id=watch.workspace_id,
                title=title,
                detail=detail,
                source=watch.source,
                error_code=error_code,
                created_at=created_at,
            )
        )

    @staticmethod
    def _is_expired(watch: LiveWatchRecord, now: int) -> bool:
        return now >= watch.created_at + watch.ttl_seconds


def _default_schedule_call(delay: float, factory: Callable[[], Any]) -> Any:
    """Arm a ``loop.call_later`` timer that spawns the tick coroutine."""
    loop = asyncio.get_running_loop()

    def _fire() -> None:
        coro = factory()
        if coro is not None:
            task = asyncio.ensure_future(coro)
            _PENDING_TICKS.add(task)
            task.add_done_callback(_PENDING_TICKS.discard)

    return loop.call_later(delay, _fire)


def _default_cancel_call(handle: Any) -> None:
    handle.cancel()
