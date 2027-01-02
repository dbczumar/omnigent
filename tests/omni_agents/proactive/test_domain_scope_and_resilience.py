"""Contracts for domain-scoped sweeps, live watches, and restart-resilient recovery.

Timers are injected as fakes and time is a plain integer, so every test is
deterministic and none of them sleep.
"""

from __future__ import annotations

import asyncio
import itertools
import threading
from collections.abc import Callable
from typing import Any

import pytest

from omnigent.omni_agents.proactive.domain_scope import (
    DEFAULT_ACTIVE_SWEEP_RRULE,
    DEFAULT_EVENT_POLL_SECONDS,
    MAX_ACTIVE_SWEEP_CADENCE_SECONDS,
    MAX_EVENT_CADENCE_SECONDS,
    PERSONAL_SOURCE_IDS,
    DomainScopeViolationError,
    pause_sweeps_for_goal,
    resume_sweeps_for_goal,
    validate_sweep_cadence,
    validate_sweep_sources,
)
from omnigent.omni_agents.proactive.live_watch import (
    LiveWatchManager,
    WatchCheckCallback,
    WatchCheckResult,
)
from omnigent.omni_agents.proactive.models import (
    AgentShape,
    DomainScopeConfig,
    LiveWatchKind,
    LiveWatchRecord,
    LiveWatchState,
    SweepErrorCode,
    SweepState,
    SystemNoticeKind,
    parse_sweep_state,
)
from omnigent.omni_agents.proactive.notices import InMemorySystemNoticeSink
from omnigent.omni_agents.proactive.resilience import (
    DEFAULT_CATCHUP_WINDOW_SECONDS,
    MAX_INTERRUPTED_RETRIES,
    InterruptedRun,
    RecoveryAction,
    SweepCandidate,
    SweepResilienceCoordinator,
)
from omnigent.omni_agents.proactive.store import ProactiveStore

# Domain scope helpers


def _scope(
    shape: AgentShape = AgentShape.OPERATIONAL_SPECIALIST,
    allowed: tuple[str, ...] = (),
    explicit_personal: tuple[str, ...] = (),
) -> DomainScopeConfig:
    return DomainScopeConfig(
        agent_id="agent-1",
        shape=shape,
        allowed_sources=allowed,
        explicit_personal_sources=explicit_personal,
        updated_at=1_000,
    )


class FakeGoalLinks:
    """In-memory link store for the Goal pause/resume cascade."""

    def __init__(self, goals: dict[str, list[str]], states: dict[str, str]) -> None:
        self.goals = goals
        self.states = states
        self.batch_read_calls = 0
        self.batch_write_calls = 0

    def list_sweep_task_ids_for_goal(self, goal_id: str) -> list[str]:
        return self.goals.get(goal_id, [])

    def get_sweep_states(
        self, scheduled_task_ids: list[str] | tuple[str, ...]
    ) -> dict[str, SweepState | None]:
        self.batch_read_calls += 1
        # ``states`` holds persisted strings; parse them here, at the store boundary.
        return {
            task_id: None
            if task_id not in self.states
            else parse_sweep_state(self.states[task_id])
            for task_id in scheduled_task_ids
        }

    def set_sweep_states(
        self, scheduled_task_ids: list[str] | tuple[str, ...], state: SweepState
    ) -> None:
        self.batch_write_calls += 1
        for task_id in scheduled_task_ids:
            self.states[task_id] = state.value


def test_personal_source_ids_and_cadence_constants_match_the_contract() -> None:
    assert (
        frozenset(
            {
                "gmail",
                "google-mail",
                "calendar",
                "google_calendar",
                "personal_dm",
                "personal_slack_dm",
                "slack_dm",
                "personal_email",
                "personal_mail",
            }
        )
        == PERSONAL_SOURCE_IDS
    )
    assert MAX_EVENT_CADENCE_SECONDS == 120
    assert MAX_ACTIVE_SWEEP_CADENCE_SECONDS == 900
    assert DEFAULT_ACTIVE_SWEEP_RRULE == "FREQ=MINUTELY;INTERVAL=15"
    assert DEFAULT_EVENT_POLL_SECONDS == 60


def test_specialized_agent_rejects_personal_gmail_and_calendar() -> None:
    for shape in (AgentShape.OPERATIONAL_SPECIALIST, AgentShape.MISSION_OWNER):
        result = validate_sweep_sources(
            _scope(shape, allowed=("jira",)), ["jira", "gmail", "calendar", "personal_dm"]
        )
        assert result.accepted_sources == ("jira",)
        assert result.rejected_sources == ("gmail", "calendar", "personal_dm")


def test_specialized_agent_defaults_to_deny_and_forbids_personal_sources() -> None:
    # Empty allowlist on a specialized agent defaults to deny.
    empty_result = validate_sweep_sources(_scope(), ["jira", "gmail"])
    assert empty_result.accepted_sources == ()
    assert empty_result.rejected_sources == ("jira", "gmail")

    # Personal sources cannot be smuggled into allowed_sources on any shape.
    with pytest.raises(ValueError, match="explicit_personal_sources"):
        _scope(allowed=("gmail", "jira"))


def test_specialized_agent_with_an_allowlist_rejects_unlisted_sources() -> None:
    result = validate_sweep_sources(_scope(allowed=("jira",)), ["jira", "pagerduty"])
    assert result.accepted_sources == ("jira",)
    assert result.rejected_sources == ("pagerduty",)


def test_source_ids_are_normalized_before_matching() -> None:
    result = validate_sweep_sources(_scope(allowed=("jira",)), ["  GMAIL ", "Jira"])
    assert result.accepted_sources == ("jira",)
    assert result.rejected_sources == ("gmail",)


def test_empty_source_id_is_rejected_not_accepted() -> None:
    result = validate_sweep_sources(_scope(), ["   "])
    assert result.accepted_sources == ()
    assert result.rejected_sources == ("",)


def test_duplicate_requests_are_reported_once() -> None:
    result = validate_sweep_sources(_scope(allowed=("jira",)), ["jira", "JIRA", "jira"])
    assert result.accepted_sources == ("jira",)


def test_chief_of_staff_with_no_allowlist_may_sweep_personal_sources() -> None:
    scope = _scope(AgentShape.PERSONAL_CHIEF_OF_STAFF)
    result = validate_sweep_sources(scope, ["gmail", "calendar", "slack"])
    assert result.accepted_sources == ("gmail", "calendar", "slack")
    assert result.rejected_sources == ()


def test_chief_of_staff_with_an_allowlist_limits_to_allowed_and_explicit_personal() -> None:
    scope = _scope(
        AgentShape.PERSONAL_CHIEF_OF_STAFF,
        allowed=("slack",),
        explicit_personal=("gmail",),
    )
    result = validate_sweep_sources(scope, ["slack", "gmail", "calendar"])
    assert result.accepted_sources == ("slack", "gmail")
    assert result.rejected_sources == ("calendar",)


def test_disconnected_source_is_reported_and_removed_from_accepted() -> None:
    result = validate_sweep_sources(
        _scope(AgentShape.PERSONAL_CHIEF_OF_STAFF),
        ["gmail", "slack"],
        connected_sources={"slack"},
    )
    assert result.accepted_sources == ("slack",)
    assert result.disconnected_sources == ("gmail",)
    assert result.rejected_sources == ()


def test_disconnected_source_emits_one_deduplicated_connector_auth_notice() -> None:
    sink = InMemorySystemNoticeSink()
    scope = _scope(AgentShape.PERSONAL_CHIEF_OF_STAFF)
    for _ in range(3):
        validate_sweep_sources(
            scope, ["gmail"], connected_sources=set(), notice_sink=sink, now=2_000
        )
    notices = sink.list_notices(agent_id="agent-1")
    assert len(notices) == 1
    assert notices[0].kind is SystemNoticeKind.CONNECTOR_AUTH
    assert notices[0].error_code is SweepErrorCode.AUTH_REQUIRED
    assert notices[0].source is None
    assert notices[0].details["sources"] == ["gmail"]
    assert notices[0].created_at == 2_000


def test_multiple_disconnected_sources_group_into_one_notice() -> None:
    sink = InMemorySystemNoticeSink()
    validate_sweep_sources(
        _scope(AgentShape.PERSONAL_CHIEF_OF_STAFF),
        ["gmail", "calendar"],
        connected_sources=set(),
        notice_sink=sink,
        now=2_000,
    )
    notices = sink.list_notices()
    assert len(notices) == 1
    assert notices[0].details["sources"] == ["calendar", "gmail"]


def test_disconnected_source_is_still_reported_without_a_sink() -> None:
    result = validate_sweep_sources(
        _scope(AgentShape.PERSONAL_CHIEF_OF_STAFF), ["gmail"], connected_sources=set()
    )
    assert result.disconnected_sources == ("gmail",)


def test_no_connected_set_means_connection_is_not_checked() -> None:
    result = validate_sweep_sources(_scope(allowed=("jira",)), ["jira"])
    assert result.accepted_sources == ("jira",)
    assert result.disconnected_sources == ()


def test_event_cadence_accepts_two_minutes_and_rejects_longer() -> None:
    validate_sweep_cadence(is_event=True, interval_seconds=120)
    validate_sweep_cadence(is_event=True, interval_seconds=DEFAULT_EVENT_POLL_SECONDS)
    with pytest.raises(DomainScopeViolationError) as exc:
        validate_sweep_cadence(is_event=True, interval_seconds=121)
    assert exc.value.code == "cadence_too_slow"


def test_event_cadence_is_not_relaxed_by_allow_digest() -> None:
    with pytest.raises(DomainScopeViolationError):
        validate_sweep_cadence(is_event=True, interval_seconds=3_600, allow_digest=True)


def test_sweep_cadence_accepts_fifteen_minutes_and_rejects_longer() -> None:
    validate_sweep_cadence(is_event=False, interval_seconds=900)
    with pytest.raises(DomainScopeViolationError) as exc:
        validate_sweep_cadence(is_event=False, interval_seconds=901)
    assert exc.value.code == "cadence_too_slow"


def test_digest_sweeps_may_run_slower_than_fifteen_minutes() -> None:
    validate_sweep_cadence(is_event=False, interval_seconds=86_400, allow_digest=True)


@pytest.mark.parametrize("interval", [0, -60])
def test_non_positive_cadence_is_refused(interval: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        validate_sweep_cadence(is_event=True, interval_seconds=interval)


def test_domain_scope_violation_is_a_value_error_with_a_code() -> None:
    err = DomainScopeViolationError("source_disconnected", "gone")
    assert isinstance(err, ValueError)
    assert err.code == "source_disconnected"


def test_goal_pause_cascades_to_active_sweeps_and_leaves_user_pauses_alone() -> None:
    links = FakeGoalLinks(
        goals={"goal-1": ["t-a", "t-b", "t-c"], "goal-2": ["t-d"]},
        states={"t-a": "active", "t-b": "paused", "t-c": "active", "t-d": "active"},
    )
    paused = pause_sweeps_for_goal("goal-1", links=links)
    assert paused == ("t-a", "t-c")
    assert links.batch_read_calls == 1
    assert links.batch_write_calls == 1
    assert links.states == {
        "t-a": "paused_by_goal",
        "t-b": "paused",
        "t-c": "paused_by_goal",
        "t-d": "active",
    }


def test_goal_resume_restores_only_sweeps_the_goal_paused() -> None:
    links = FakeGoalLinks(
        goals={"goal-1": ["t-a", "t-b"]},
        states={"t-a": "paused_by_goal", "t-b": "paused"},
    )
    resumed = resume_sweeps_for_goal("goal-1", links=links)
    assert resumed == ("t-a",)
    assert links.states == {"t-a": "active", "t-b": "paused"}


def test_goal_pause_and_resume_are_idempotent() -> None:
    links = FakeGoalLinks(goals={"goal-1": ["t-a"]}, states={"t-a": "active"})
    assert pause_sweeps_for_goal("goal-1", links=links) == ("t-a",)
    assert pause_sweeps_for_goal("goal-1", links=links) == ()
    assert resume_sweeps_for_goal("goal-1", links=links) == ("t-a",)
    assert resume_sweeps_for_goal("goal-1", links=links) == ()
    # A pass that moves nothing still reads once but never writes.
    assert (links.batch_read_calls, links.batch_write_calls) == (4, 2)


def test_goal_cascade_refuses_an_unknown_persisted_sweep_state() -> None:
    links = FakeGoalLinks(goals={"goal-1": ["t-a"]}, states={"t-a": "snoozed"})
    with pytest.raises(ValueError, match="unknown sweep state 'snoozed'"):
        pause_sweeps_for_goal("goal-1", links=links)
    assert links.batch_write_calls == 0


def test_goal_with_no_linked_sweeps_changes_nothing() -> None:
    links = FakeGoalLinks(goals={}, states={})
    assert pause_sweeps_for_goal("missing", links=links) == ()
    assert links.states == {}
    assert (links.batch_read_calls, links.batch_write_calls) == (0, 0)


# Live watches


class Clock:
    def __init__(self, start: int = 1_000) -> None:
        self.t = start

    def __call__(self) -> float:
        return float(self.t)


class FakeTimers:
    """Stands in for the event loop: timers are held until a test fires them."""

    def __init__(self) -> None:
        self.pending: dict[int, Callable[[], Any]] = {}
        self.delays: dict[int, float] = {}
        self.cancelled: list[int] = []
        self._ids = itertools.count(1)

    def schedule(self, delay: float, factory: Callable[[], Any]) -> int:
        handle = next(self._ids)
        self.pending[handle] = factory
        self.delays[handle] = delay
        return handle

    def cancel(self, handle: int) -> None:
        self.pending.pop(handle, None)
        self.cancelled.append(handle)

    async def fire_all(self) -> None:
        """Run each currently armed timer once; checks re-arm new handles."""
        for handle in list(self.pending):
            factory = self.pending.pop(handle, None)
            if factory is not None:
                await factory()


class ScriptedCheck:
    """A check callback that returns or raises scripted outcomes in order."""

    def __init__(self, *outcomes: WatchCheckResult | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[str] = []

    async def __call__(self, watch: LiveWatchRecord) -> WatchCheckResult:
        self.calls.append(watch.id)
        outcome = self.outcomes.pop(0) if self.outcomes else WatchCheckResult()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _watch(
    watch_id: str = "w1",
    agent_id: str = "agent-1",
    *,
    interval: int = 60,
    ttl: int = 86_400,
    created_at: int = 1_000,
) -> LiveWatchRecord:
    return LiveWatchRecord(
        id=watch_id,
        agent_id=agent_id,
        kind=LiveWatchKind.ROLLOUT,
        target_ref="rollout:42",
        source="deploy",
        title=f"Ramp {watch_id}",
        check_interval_seconds=interval,
        ttl_seconds=ttl,
        created_at=created_at,
    )


@pytest.fixture
def store(tmp_path) -> ProactiveStore:
    return ProactiveStore(f"sqlite:///{tmp_path / 'watch.db'}")


def _manager(
    store: ProactiveStore,
    clock: Clock,
    timers: FakeTimers,
    check: WatchCheckCallback,
    sink: InMemorySystemNoticeSink | None = None,
) -> LiveWatchManager:
    return LiveWatchManager(
        store,
        on_check=check,
        notice_sink=sink,
        now=clock,
        schedule_call=timers.schedule,
        cancel_call=timers.cancel,
    )


def test_start_watch_persists_and_arms_at_its_check_interval(store: ProactiveStore) -> None:
    clock, timers = Clock(), FakeTimers()
    manager = _manager(store, clock, timers, ScriptedCheck())
    manager.start_watch(_watch(interval=90))
    stored = store.get_live_watch("w1")
    assert stored is not None and stored.state is LiveWatchState.ACTIVE
    assert list(timers.delays.values()) == [90.0]


async def test_tick_without_resolution_counts_the_check_and_rearms(store: ProactiveStore) -> None:
    clock, timers = Clock(), FakeTimers()
    check = ScriptedCheck(WatchCheckResult(summary="still ramping"))
    manager = _manager(store, clock, timers, check)
    manager.start_watch(_watch())
    clock.t = 1_060
    await timers.fire_all()
    stored = store.get_live_watch("w1")
    assert stored is not None
    assert stored.state is LiveWatchState.ACTIVE
    assert stored.check_count == 1
    assert stored.last_checked_at == 1_060
    assert check.calls == ["w1"]
    assert len(timers.pending) == 1


async def test_tick_that_resolves_marks_watch_resolved_and_stops_timer(
    store: ProactiveStore,
) -> None:
    clock, timers = Clock(), FakeTimers()
    check = ScriptedCheck(WatchCheckResult(resolved=True, summary="rollout reached 100%"))
    manager = _manager(store, clock, timers, check)
    manager.start_watch(_watch())
    await timers.fire_all()
    stored = store.get_live_watch("w1")
    assert stored is not None
    assert stored.state is LiveWatchState.RESOLVED
    assert stored.resolution_summary == "rollout reached 100%"
    assert timers.pending == {}


async def test_check_that_raises_is_reported_and_the_loop_keeps_running(
    store: ProactiveStore,
) -> None:
    clock, timers = Clock(), FakeTimers()
    sink = InMemorySystemNoticeSink()
    check = ScriptedCheck(RuntimeError("dashboard unreachable"), WatchCheckResult())
    manager = _manager(store, clock, timers, check, sink)
    manager.start_watch(_watch())
    await timers.fire_all()
    await timers.fire_all()
    stored = store.get_live_watch("w1")
    assert stored is not None and stored.state is LiveWatchState.ACTIVE
    assert stored.check_count == 2
    assert check.calls == ["w1", "w1"]
    [notice] = sink.list_notices()
    assert notice.kind is SystemNoticeKind.AUTOMATION_ERROR
    assert notice.error_code is SweepErrorCode.EXECUTION_FAILED
    assert "dashboard unreachable" in notice.detail


async def test_repeated_check_errors_surface_one_deduplicated_notice(
    store: ProactiveStore,
) -> None:
    clock, timers = Clock(), FakeTimers()
    sink = InMemorySystemNoticeSink()
    check = ScriptedCheck(
        *[WatchCheckResult(error_code=SweepErrorCode.AUTH_REQUIRED) for _ in range(4)]
    )
    manager = _manager(store, clock, timers, check, sink)
    manager.start_watch(_watch())
    for _ in range(4):
        await timers.fire_all()
    assert len(sink.list_notices()) == 1
    assert sink.list_notices()[0].kind is SystemNoticeKind.CONNECTOR_AUTH
    assert len(timers.pending) == 1
    stored = store.get_live_watch("w1")
    assert stored is not None and stored.check_count == 4


async def test_tick_past_the_ttl_expires_without_running_the_check(
    store: ProactiveStore,
) -> None:
    clock, timers = Clock(), FakeTimers()
    sink = InMemorySystemNoticeSink()
    check = ScriptedCheck()
    manager = _manager(store, clock, timers, check, sink)
    manager.start_watch(_watch(interval=60, ttl=120, created_at=1_000))
    clock.t = 1_060
    await timers.fire_all()
    clock.t = 1_120
    await timers.fire_all()
    stored = store.get_live_watch("w1")
    assert stored is not None and stored.state is LiveWatchState.EXPIRED
    assert check.calls == ["w1"]
    assert timers.pending == {}
    assert [n.kind for n in sink.list_notices()] == [SystemNoticeKind.AUTOMATION_ERROR]


async def test_expiry_does_not_report_a_watch_resolved_after_the_tick_read_it(
    store: ProactiveStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, timers = Clock(), FakeTimers()
    sink = InMemorySystemNoticeSink()
    manager = _manager(store, clock, timers, ScriptedCheck(), sink)
    manager.start_watch(_watch(interval=60, ttl=60, created_at=1_000))
    read_while_active = store.get_live_watch("w1")
    # The resolve commits between the tick's read and its expiry write.
    store.transition_live_watch("w1", LiveWatchState.RESOLVED, resolution_summary="done")
    monkeypatch.setattr(store, "get_live_watch", lambda _watch_id: read_while_active)
    clock.t = 1_060
    await timers.fire_all()
    assert sink.list_notices() == []


async def test_resolve_during_a_tick_store_write_leaves_no_timer_armed(
    store: ProactiveStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, timers = Clock(), FakeTimers()
    check = ScriptedCheck(WatchCheckResult(error_code=SweepErrorCode.EXECUTION_FAILED))
    manager = _manager(store, clock, timers, check)
    manager.start_watch(_watch())
    entered, release = threading.Event(), threading.Event()
    record_check = store.record_live_watch_check

    def _blocking_record_check(watch_id: str, checked_at: int) -> bool:
        entered.set()
        release.wait(timeout=10)
        return record_check(watch_id, checked_at)

    monkeypatch.setattr(store, "record_live_watch_check", _blocking_record_check)
    tick = asyncio.ensure_future(timers.fire_all())
    await asyncio.to_thread(entered.wait, 10)
    resolve = asyncio.ensure_future(manager.resolve_watch_async("w1", "done"))
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    await asyncio.gather(tick, resolve)
    assert resolve.result() is True
    stored = store.get_live_watch("w1")
    assert stored is not None and stored.state is LiveWatchState.RESOLVED
    assert timers.pending == {}


async def test_update_during_a_resolve_write_leaves_no_timer_armed(
    store: ProactiveStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, timers = Clock(), FakeTimers()
    manager = _manager(store, clock, timers, ScriptedCheck())
    manager.start_watch(_watch())
    entered, release = threading.Event(), threading.Event()
    transition = store.transition_live_watch

    def _blocking_transition(*args: Any, **kwargs: Any) -> bool:
        entered.set()
        release.wait(timeout=10)
        return transition(*args, **kwargs)

    monkeypatch.setattr(store, "transition_live_watch", _blocking_transition)
    resolve = asyncio.ensure_future(manager.resolve_watch_async("w1", "done"))
    await asyncio.to_thread(entered.wait, 10)
    update = asyncio.ensure_future(manager.update_watch_async("w1", check_interval_seconds=90))
    for _ in range(20):
        await asyncio.sleep(0.01)
    release.set()
    await asyncio.gather(resolve, update)
    assert resolve.result() is True
    assert update.result() is None
    assert timers.pending == {}


async def test_tick_for_a_watch_that_left_active_does_nothing(store: ProactiveStore) -> None:
    clock, timers = Clock(), FakeTimers()
    check = ScriptedCheck()
    manager = _manager(store, clock, timers, check)
    manager.start_watch(_watch())
    store.transition_live_watch("w1", LiveWatchState.CANCELED)
    await timers.fire_all()
    assert check.calls == []
    assert timers.pending == {}


def test_resolve_watch_cancels_its_timer_and_is_idempotent(store: ProactiveStore) -> None:
    clock, timers = Clock(), FakeTimers()
    manager = _manager(store, clock, timers, ScriptedCheck())
    manager.start_watch(_watch())
    assert manager.resolve_watch("w1", "done") is True
    assert len(timers.cancelled) == 1
    assert timers.pending == {}
    assert manager.resolve_watch("w1", "again") is False
    stored = store.get_live_watch("w1")
    assert stored is not None and stored.resolution_summary == "done"


def test_cancel_watch_marks_canceled_with_reason(store: ProactiveStore) -> None:
    clock, timers = Clock(), FakeTimers()
    manager = _manager(store, clock, timers, ScriptedCheck())
    manager.start_watch(_watch())
    assert manager.cancel_watch("w1", reason="incident moved") is True
    stored = store.get_live_watch("w1")
    assert stored is not None
    assert stored.state is LiveWatchState.CANCELED
    assert stored.resolution_summary == "incident moved"
    assert timers.pending == {}


def test_stop_cancels_every_armed_timer_but_keeps_watches_active(
    store: ProactiveStore,
) -> None:
    clock, timers = Clock(), FakeTimers()
    manager = _manager(store, clock, timers, ScriptedCheck())
    manager.start_watch(_watch("w1"))
    manager.start_watch(_watch("w2"))
    manager.stop()
    assert timers.pending == {}
    assert len(timers.cancelled) == 2
    stored = store.get_live_watch("w2")
    assert stored is not None and stored.state is LiveWatchState.ACTIVE


def test_rehydrate_after_restart_rearms_watches_from_the_store(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'restart.db'}"
    clock = Clock()
    before = _manager(ProactiveStore(url), clock, FakeTimers(), ScriptedCheck())
    before.start_watch(_watch("w1", agent_id="agent-1"))
    before.start_watch(_watch("w2", agent_id="agent-2"))

    # A new process: fresh store, fresh timers, no memory of the old handles.
    after_timers = FakeTimers()
    after = _manager(ProactiveStore(url), clock, after_timers, ScriptedCheck())
    assert after.rehydrate_active_watches(agent_id="agent-1") == 1
    assert len(after_timers.pending) == 1
    assert after.rehydrate_active_watches() == 2
    assert len(after_timers.pending) == 2, "a second rehydrate must not duplicate timers"


async def test_watch_rehydrated_after_restart_keeps_ticking(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'tick.db'}"
    clock = Clock()
    _manager(ProactiveStore(url), clock, FakeTimers(), ScriptedCheck()).start_watch(_watch())
    timers = FakeTimers()
    check = ScriptedCheck(WatchCheckResult(resolved=True, summary="ramp complete"))
    after = _manager(ProactiveStore(url), clock, timers, check)
    after.rehydrate_active_watches()
    clock.t = 1_060
    await timers.fire_all()
    stored = ProactiveStore(url).get_live_watch("w1")
    assert stored is not None and stored.state is LiveWatchState.RESOLVED


def test_rehydrate_expires_watches_past_their_ttl_and_notifies_once(tmp_path) -> None:
    url = f"sqlite:///{tmp_path / 'expire.db'}"
    clock = Clock(1_000)
    _manager(ProactiveStore(url), clock, FakeTimers(), ScriptedCheck()).start_watch(
        _watch("old", ttl=120, created_at=1_000)
    )
    _manager(ProactiveStore(url), clock, FakeTimers(), ScriptedCheck()).start_watch(
        _watch("fresh", ttl=86_400, created_at=1_000)
    )
    clock.t = 5_000
    sink = InMemorySystemNoticeSink()
    timers = FakeTimers()
    restarted = _manager(ProactiveStore(url), clock, timers, ScriptedCheck(), sink)
    assert restarted.rehydrate_active_watches() == 1
    old = ProactiveStore(url).get_live_watch("old")
    assert old is not None and old.state is LiveWatchState.EXPIRED
    assert len(sink.list_notices()) == 1
    assert len(timers.pending) == 1
    restarted.rehydrate_active_watches()
    assert len(sink.list_notices()) == 1


def test_check_interval_bounds_come_from_the_model(store: ProactiveStore) -> None:
    with pytest.raises(ValueError):
        _watch(interval=121)


# Restart-resilient recovery


class Dispatcher:
    """Records dispatches. ``result`` is what each dispatch reports."""

    def __init__(self, result: bool = True, raises: bool = False) -> None:
        self.result = result
        self.raises = raises
        self.catchups: list[tuple[str, str]] = []
        self.retries: list[tuple[InterruptedRun, str]] = []

    async def catchup(self, task_id: str, host: str) -> bool:
        self.catchups.append((task_id, host))
        if self.raises:
            raise RuntimeError("host rejected dispatch")
        return self.result

    async def retry(self, run: InterruptedRun, host: str) -> bool:
        self.retries.append((run, host))
        if self.raises:
            raise RuntimeError("host rejected dispatch")
        return self.result


NOW = 100_000


def _sweep(
    task_id: str = "t1",
    *,
    next_run_at: int = NOW - 10,
    interval: int = 300,
    host: str | None = "h1",
    agent: str = "agent-1",
    state: str = "active",
) -> SweepCandidate:
    return SweepCandidate(
        scheduled_task_id=task_id,
        agent_id=agent,
        host_id=host,
        next_run_at=next_run_at,
        interval_seconds=interval,
        state=state,
    )


def _run(
    task_id: str = "t1",
    *,
    host: str | None = "h1",
    retry_count: int = 0,
    run_id: str = "run-1",
    agent: str = "agent-1",
) -> InterruptedRun:
    return InterruptedRun(
        run_id=run_id,
        scheduled_task_id=task_id,
        agent_id=agent,
        host_id=host,
        retry_count=retry_count,
        started_at=NOW - 60,
    )


async def _recover(
    dispatcher: Dispatcher,
    *,
    sweeps: list[SweepCandidate] | None = None,
    runs: list[InterruptedRun] | None = None,
    online: list[str] | None = None,
    sink: InMemorySystemNoticeSink | None = None,
    **kwargs: Any,
) -> list[RecoveryAction]:
    return await SweepResilienceCoordinator().recover_on_startup_or_reconnect(
        sweeps=sweeps or [],
        interrupted_runs=runs or [],
        online_host_ids=["h1"] if online is None else online,
        now=NOW,
        dispatch_catchup=dispatcher.catchup,
        dispatch_retry=dispatcher.retry,
        notice_sink=sink,
        **kwargs,
    )


async def test_missed_ticks_coalesce_into_one_catchup_dispatch() -> None:
    dispatcher = Dispatcher()
    # Due 910s ago at a 300s cadence: ticks at +0, +300, +600, +900 all missed.
    sweep = _sweep(next_run_at=NOW - 910, interval=300)
    actions = await _recover(dispatcher, sweeps=[sweep])
    assert dispatcher.catchups == [("t1", "h1")]
    assert actions == [
        RecoveryAction(
            kind="catchup_missed",
            scheduled_task_id="t1",
            agent_id="agent-1",
            target_host_id="h1",
            missed_ticks_coalesced=4,
        )
    ]


async def test_a_sweep_due_right_now_coalesces_a_single_tick() -> None:
    dispatcher = Dispatcher()
    actions = await _recover(dispatcher, sweeps=[_sweep(next_run_at=NOW, interval=300)])
    assert actions[0].missed_ticks_coalesced == 1


async def test_future_or_inactive_sweeps_are_not_dispatched() -> None:
    dispatcher = Dispatcher()
    sweeps = [
        _sweep("future", next_run_at=NOW + 5),
        _sweep("paused", next_run_at=NOW - 5, state="paused_by_goal"),
    ]
    assert await _recover(dispatcher, sweeps=sweeps) == []
    assert dispatcher.catchups == []


async def test_ticks_older_than_the_catchup_window_are_skipped_not_replayed() -> None:
    dispatcher = Dispatcher()
    stale = _sweep(next_run_at=NOW - DEFAULT_CATCHUP_WINDOW_SECONDS - 1)
    actions = await _recover(dispatcher, sweeps=[stale])
    assert dispatcher.catchups == []
    assert [a.kind for a in actions] == ["skipped_outside_window"]


async def test_catchup_window_boundary_is_inclusive() -> None:
    dispatcher = Dispatcher()
    edge = _sweep(next_run_at=NOW - DEFAULT_CATCHUP_WINDOW_SECONDS)
    await _recover(dispatcher, sweeps=[edge])
    assert len(dispatcher.catchups) == 1


async def test_sweep_fails_over_to_first_healthy_host_when_its_host_is_offline() -> None:
    dispatcher = Dispatcher()
    actions = await _recover(
        dispatcher,
        sweeps=[_sweep(host="h1")],
        online=["h2", "h3"],
    )
    assert dispatcher.catchups == [("t1", "h2")]
    assert actions[0].kind == "failover_host"
    assert actions[0].target_host_id == "h2"


async def test_sweep_keeps_its_host_when_that_host_is_online() -> None:
    dispatcher = Dispatcher()
    actions = await _recover(
        dispatcher,
        sweeps=[_sweep(host="h3")],
        online=["h2", "h3"],
    )
    assert dispatcher.catchups == [("t1", "h3")]
    assert actions[0].kind == "catchup_missed"


async def test_no_online_host_emits_one_deduplicated_notice_for_many_sweeps() -> None:
    dispatcher = Dispatcher()
    sink = InMemorySystemNoticeSink()
    sweeps = [_sweep(f"t{i}", host="h1") for i in range(5)]
    actions = await _recover(dispatcher, sweeps=sweeps, online=[], sink=sink)
    assert dispatcher.catchups == []
    notices = sink.list_notices()
    assert len(notices) == 1
    assert notices[0].kind is SystemNoticeKind.HOST_OFFLINE
    assert [a.kind for a in actions] == ["host_offline_notice"]


async def test_no_online_host_notice_is_shared_by_retries_and_sweeps_of_one_agent() -> None:
    dispatcher = Dispatcher()
    sink = InMemorySystemNoticeSink()
    actions = await _recover(
        dispatcher,
        sweeps=[_sweep("t1", host="h1"), _sweep("t2", host="h1")],
        runs=[_run("t3", host="h1")],
        online=[],
        sink=sink,
    )
    assert len(sink.list_notices()) == 1
    assert sum(a.kind == "host_offline_notice" for a in actions) == 1


async def test_no_host_notice_is_per_agent() -> None:
    dispatcher = Dispatcher()
    sink = InMemorySystemNoticeSink()
    await _recover(
        dispatcher,
        sweeps=[_sweep("t1", agent="agent-1"), _sweep("t2", agent="agent-2")],
        online=[],
        sink=sink,
    )
    assert {n.agent_id for n in sink.list_notices()} == {"agent-1", "agent-2"}


async def test_interrupted_run_is_retried_with_its_attempt_count_incremented() -> None:
    dispatcher = Dispatcher()
    run = _run("t1", host="h1", retry_count=0)
    actions = await _recover(dispatcher, runs=[run], online=["h2"])
    [(dispatched_run, host)] = dispatcher.retries
    assert host == "h2"
    assert dispatched_run.retry_count == 1
    assert run.retry_count == 0, "the caller's run record is not mutated"
    assert actions == [
        RecoveryAction(
            kind="retry_interrupted",
            scheduled_task_id="t1",
            agent_id="agent-1",
            target_host_id="h2",
            run_id="run-1",
        )
    ]


async def test_interrupted_run_returns_to_its_host_once_that_host_is_back() -> None:
    dispatcher = Dispatcher()
    await _recover(dispatcher, runs=[_run("t1", host="h2")], online=["h1", "h2"])
    assert dispatcher.retries[0][1] == "h2"


async def test_interrupted_run_at_the_retry_cap_is_skipped_with_an_error_notice() -> None:
    dispatcher = Dispatcher()
    sink = InMemorySystemNoticeSink()
    run = _run("t1", retry_count=MAX_INTERRUPTED_RETRIES)
    actions = await _recover(dispatcher, runs=[run], sink=sink)
    assert dispatcher.retries == []
    assert [a.kind for a in actions] == ["skipped_retry_cap"]
    [notice] = sink.list_notices()
    assert notice.kind is SystemNoticeKind.AUTOMATION_ERROR


async def test_retry_cap_notice_is_deduplicated_per_task() -> None:
    dispatcher = Dispatcher()
    sink = InMemorySystemNoticeSink()
    runs = [
        _run("t1", retry_count=MAX_INTERRUPTED_RETRIES, run_id="run-a"),
        _run("t1", retry_count=MAX_INTERRUPTED_RETRIES, run_id="run-b"),
    ]
    await _recover(dispatcher, runs=runs, sink=sink)
    assert len(sink.list_notices()) == 1


async def test_retry_below_the_cap_still_runs_at_the_boundary() -> None:
    dispatcher = Dispatcher()
    await _recover(dispatcher, runs=[_run("t1", retry_count=MAX_INTERRUPTED_RETRIES - 1)])
    assert len(dispatcher.retries) == 1


async def test_task_retried_in_this_pass_is_not_also_caught_up() -> None:
    dispatcher = Dispatcher()
    actions = await _recover(
        dispatcher,
        runs=[_run("t1", host="h1")],
        sweeps=[_sweep("t1", next_run_at=NOW - 600)],
        online=["h1"],
    )
    assert len(dispatcher.retries) == 1
    assert dispatcher.catchups == []
    assert [a.kind for a in actions] == ["retry_interrupted"]


async def test_duplicate_sweep_candidates_dispatch_once() -> None:
    dispatcher = Dispatcher()
    await _recover(dispatcher, sweeps=[_sweep("t1"), _sweep("t1")])
    assert len(dispatcher.catchups) == 1


async def test_a_dispatch_that_reports_failure_records_no_action() -> None:
    dispatcher = Dispatcher(result=False)
    actions = await _recover(dispatcher, sweeps=[_sweep("t1")], runs=[_run("t2")])
    assert len(dispatcher.catchups) == 1
    assert len(dispatcher.retries) == 1
    assert actions == []


async def test_a_dispatch_that_raises_counts_as_failed_and_does_not_abort_the_pass() -> None:
    dispatcher = Dispatcher(raises=True)
    actions = await _recover(
        dispatcher,
        sweeps=[_sweep("t1"), _sweep("t2")],
    )
    assert [task for task, _ in dispatcher.catchups] == ["t1", "t2"]
    assert actions == []


async def test_recovery_works_without_a_notice_sink() -> None:
    dispatcher = Dispatcher()
    actions = await _recover(dispatcher, sweeps=[_sweep("t1", host="gone")], online=[])
    assert [a.kind for a in actions] == ["host_offline_notice"]


async def test_catchup_window_and_retry_cap_are_configurable() -> None:
    dispatcher = Dispatcher()
    old = _sweep(next_run_at=NOW - 500)
    actions = await _recover(dispatcher, sweeps=[old], catchup_window_seconds=100)
    assert actions[0].kind == "skipped_outside_window"
    actions = await _recover(dispatcher, runs=[_run("t9", retry_count=1)], max_retries=1)
    assert actions[0].kind == "skipped_retry_cap"
