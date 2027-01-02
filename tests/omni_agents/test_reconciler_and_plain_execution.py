"""Plain-task execution and the Factory-signal reconciler against a real SQLite database."""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Iterator

import pytest

from omnigent.db.utils import get_or_create_engine
from omnigent.entities import Conversation
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.factory.runtime import FactoryRuntime, SessionTurnEnd
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents.lifecycle_graph import InvalidTransitionError
from omnigent.omni_agents.models import (
    NeedsYouItemKind,
    NoticeActionKind,
    ProgressCardPayload,
    SystemNoticeKind,
    TaskLifecycle,
    TaskLifecycleState,
)
from omnigent.omni_agents.plain_execution import PlainTaskDispatcher, WorkerLaunchResult
from omnigent.omni_agents.reconciler import (
    HOST_OFFLINE_HOLD_STATE,
    STALLED_NOTICE_KIND,
    OmniOrchestrationReconciler,
    TurnFailureCode,
)
from omnigent.omni_agents.state_machine import TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore
from omnigent.runner.launch_failure import BUDGET_EXHAUSTED
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.util.uuid import nonsecret_uuid4_hex

S = TaskLifecycleState
OWNER = "owner@example.test"
AGENT = nonsecret_uuid4_hex()
START = 1_700_000_000
# A time far enough past every write in a test that all running tasks look stalled.
LATER = START + 100_000
# Hosts and sessions are stored as uuids.
HOST_A = nonsecret_uuid4_hex()
HOST_B = nonsecret_uuid4_hex()
DIRECT_SESSION = nonsecret_uuid4_hex()


class Launcher:
    """Starts a fresh worker session id per launch on one host, recording each task."""

    def __init__(self, host_id: str = HOST_A) -> None:
        self.host_id = host_id
        self.launched: list[str] = []

    def __call__(self, task: TaskLifecycle) -> WorkerLaunchResult:
        self.launched.append(task.id)
        return WorkerLaunchResult(worker_session_id=uuid.uuid4().hex, host_id=self.host_id)


class Cards:
    """Collects the progress cards posted to requesters."""

    def __init__(self) -> None:
        self.cards: list[ProgressCardPayload] = []

    def __call__(self, task: TaskLifecycle, card: ProgressCardPayload) -> None:
        assert card.task_id == task.id
        self.cards.append(card)


@pytest.fixture
def store(db_uri: str) -> SqlAlchemyOmniOrchestrationStore:
    return SqlAlchemyOmniOrchestrationStore(
        get_or_create_engine(db_uri), clock=itertools.count(START).__next__
    )


@pytest.fixture
def machine(store: SqlAlchemyOmniOrchestrationStore) -> TaskStateMachine:
    return TaskStateMachine(store)


@pytest.fixture
def launcher() -> Launcher:
    return Launcher()


@pytest.fixture
def cards() -> Cards:
    return Cards()


@pytest.fixture
def dispatcher(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    launcher: Launcher,
    cards: Cards,
) -> PlainTaskDispatcher:
    return PlainTaskDispatcher(machine, store=store, worker_launcher=launcher, card_sink=cards)


@pytest.fixture
def reconciler(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    cards: Cards,
) -> OmniOrchestrationReconciler:
    return OmniOrchestrationReconciler(store, machine, dispatcher=dispatcher, card_sink=cards)


def _running(
    machine: TaskStateMachine, dispatcher: PlainTaskDispatcher, title: str = "Fix the build"
) -> TaskLifecycle:
    task = machine.create_task(
        owner_user_id=OWNER,
        agent_id=AGENT,
        project_id=nonsecret_uuid4_hex(),
        title=title,
        requester_session_id=nonsecret_uuid4_hex(),
    )
    running, _ = dispatcher.dispatch(task.id, owner_user_id=OWNER)
    return running


def _state(store: SqlAlchemyOmniOrchestrationStore, task: TaskLifecycle) -> TaskLifecycleState:
    current = store.get_task(task.id)
    assert current is not None
    return current.state


def _turn(
    session_id: str, status: str, model: str | None = None, failure_code: str | None = None
) -> SessionTurnEnd:
    conversation = Conversation(
        id=session_id,
        root_conversation_id=session_id,
        created_at=0,
        updated_at=0,
        model_override=model,
    )
    return SessionTurnEnd(conversation, OWNER, status, failure_code=failure_code)


# --- Plain execution ------------------------------------------------------------


def test_dispatch_then_complete_runs_one_worker_and_reports_straight_back(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    launcher: Launcher,
    cards: Cards,
) -> None:
    task = _running(machine, dispatcher)
    assert task.state == S.RUNNING and task.host_id == HOST_A
    assert task.change_summary == "Started: Fix the build"
    assert task.worker_session_id is not None

    finished = dispatcher.complete_worker(task.worker_session_id, result_summary="Build is green")

    assert finished is not None
    done, card = finished
    assert done.state == S.DONE and done.result_summary == "Build is green"
    assert card is not None and card.requester_session_id == task.requester_session_id
    assert [c.state for c in cards.cards] == [S.RUNNING, S.DONE]
    # One worker, no hand-offs, and a repeated report changes nothing.
    assert launcher.launched == [task.id]
    assert store.list_handoffs_for_task(task.id) == []
    assert dispatcher.complete_worker(task.worker_session_id, result_summary="again") is None
    assert len(cards.cards) == 2


def test_a_failed_worker_leaves_its_task_stuck_with_its_result(
    machine: TaskStateMachine, dispatcher: PlainTaskDispatcher
) -> None:
    task = _running(machine, dispatcher)
    assert task.worker_session_id is not None
    result = dispatcher.complete_worker(
        task.worker_session_id, result_summary="Tests fail", succeeded=False
    )
    assert result is not None
    stuck, _ = result
    assert stuck.state == S.STUCK and stuck.result_summary == "Tests fail"
    assert stuck.change_summary == "Could not finish: Fix the build"


def test_dispatch_checks_the_owner_and_needs_a_worker(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    bare = PlainTaskDispatcher(machine, store=store)
    task = machine.create_task(
        owner_user_id=OWNER, agent_id=AGENT, project_id=nonsecret_uuid4_hex(), title="Tidy up"
    )
    with pytest.raises(KeyError):
        bare.dispatch(task.id, owner_user_id="someone-else@example.test")
    with pytest.raises(ValueError, match="worker"):
        bare.dispatch(task.id)
    running, _ = bare.dispatch(task.id, worker_session_id=DIRECT_SESSION, host_id=HOST_B)
    assert running.worker_session_id == DIRECT_SESSION and running.host_id == HOST_B


def test_dispatching_a_running_or_ended_task_never_starts_a_worker(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    launcher: Launcher,
) -> None:
    task = _running(machine, dispatcher)
    with pytest.raises(InvalidTransitionError, match="already has a running worker"):
        dispatcher.dispatch(task.id, owner_user_id=OWNER)
    assert launcher.launched == [task.id]
    current = store.get_task(task.id)
    assert current is not None and current.worker_session_id == task.worker_session_id

    machine.transition_task(task.id, S.CANCELED, change_summary="Canceled")
    with pytest.raises(InvalidTransitionError):
        dispatcher.dispatch(task.id, owner_user_id=OWNER, allow_restart=True)
    assert launcher.launched == [task.id]


# --- Turn ends ------------------------------------------------------------------


def test_a_completed_turn_finishes_the_task(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
) -> None:
    task = _running(machine, dispatcher)
    assert task.worker_session_id is not None
    reconciler.on_turn_ended(_turn(task.worker_session_id, "interrupted"))
    assert _state(store, task) == S.RUNNING
    reconciler.on_turn_ended(_turn(task.worker_session_id, "completed"))
    assert _state(store, task) == S.DONE
    reconciler.on_turn_ended(_turn(task.worker_session_id, "failed"))  # Late: a no-op.
    assert _state(store, task) == S.DONE


def test_a_duplicate_completed_turn_is_a_no_op(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
    cards: Cards,
) -> None:
    task = _running(machine, dispatcher)
    assert task.worker_session_id is not None
    reconciler.on_turn_ended(_turn(task.worker_session_id, "completed"))
    done = store.get_task(task.id)
    reconciler.on_turn_ended(_turn(task.worker_session_id, "completed"))
    assert store.get_task(task.id) == done and done is not None and done.state == S.DONE
    assert [c.state for c in cards.cards] == [S.RUNNING, S.DONE]
    # The state machine itself treats a repeated completion as a no-op too.
    again, card = machine.complete_worker_task(task.id, succeeded=True, change_summary="again")
    assert again == done and card is None


def test_a_result_reported_while_waiting_finishes_in_one_transaction(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    cards: Cards,
) -> None:
    task = _running(machine, dispatcher)
    assert task.worker_session_id is not None
    machine.transition_task(task.id, S.WAITING_ON_DEPENDENCY, change_summary="Waiting")
    finished = dispatcher.complete_worker(task.worker_session_id, result_summary="Shipped")
    assert finished is not None and finished[0].state == S.DONE
    assert finished[0].result_summary == "Shipped"
    assert cards.cards[-1].state == S.DONE


def test_a_cancelled_turn_cancels_the_task(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
) -> None:
    task = _running(machine, dispatcher)
    assert task.worker_session_id is not None
    reconciler.on_turn_ended(_turn(task.worker_session_id, "cancelled"))
    assert _state(store, task) == S.CANCELED
    reconciler.on_turn_ended(_turn(task.worker_session_id, "cancelled"))
    assert _state(store, task) == S.CANCELED


def test_an_exhausted_budget_pauses_tasks_behind_one_banner(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
) -> None:
    first = _running(machine, dispatcher, "Fix the build")
    second = _running(machine, dispatcher, "Write the release notes")
    for task in (first, second):
        assert task.worker_session_id is not None
        reconciler.on_turn_ended(
            _turn(task.worker_session_id, "failed", "model-x", failure_code="budget_exhausted")
        )

    assert _state(store, first) == _state(store, second) == S.PAUSED_BUDGET
    feed = store.list_needs_you_feed(OWNER)
    assert feed.items == []
    [banner] = feed.systemic_banners
    assert banner.group_key == "budget:model-x"
    assert banner.notice_kind == SystemNoticeKind.BUDGET_EXHAUSTED
    assert sorted(banner.affected_task_ids) == sorted([first.id, second.id])
    notices, _ = store.list_system_notices(OWNER)
    assert [n.group_key for n in notices] == ["budget:model-x"]


def test_budget_wording_without_the_typed_code_does_not_pause(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
) -> None:
    task = _running(machine, dispatcher, "Plan the budget limit review")
    assert task.worker_session_id is not None
    conversation = _turn(task.worker_session_id, "failed", "model-x").conversation
    reconciler.on_turn_ended(
        SessionTurnEnd(
            conversation,
            OWNER,
            "failed",
            failure_code="native_turn_error",
            result_summary='Budget "team" has reached its limit; rate limit is set to 0.',
        )
    )

    assert _state(store, task) != S.PAUSED_BUDGET
    assert all(
        n.notice_kind != SystemNoticeKind.BUDGET_EXHAUSTED
        for n in store.list_system_notices(OWNER)[0]
    )


def test_the_budget_failure_code_matches_the_native_classifier() -> None:
    assert TurnFailureCode.BUDGET_EXHAUSTED == BUDGET_EXHAUSTED


@pytest.mark.parametrize(
    ("status", "failure_code"),
    [
        ("failed", None),
        ("failed", "rate_limited"),
        ("incomplete", None),
    ],
)
def test_transient_failed_or_incomplete_turn_auto_retries_once_quietly(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
    launcher: Launcher,
    cards: Cards,
    status: str,
    failure_code: str | None,
) -> None:
    task = _running(machine, dispatcher)
    first_worker = task.worker_session_id
    assert first_worker is not None
    assert len(cards.cards) == 1

    reconciler.on_turn_ended(_turn(first_worker, status, failure_code=failure_code))

    retried = store.get_task(task.id)
    assert retried is not None
    assert retried.state == S.RUNNING
    assert retried.stall_restart_count == 1
    assert retried.worker_session_id is not None and retried.worker_session_id != first_worker
    assert launcher.launched == [task.id, task.id]
    assert store.list_system_notices(OWNER)[0] == []
    feed = store.list_needs_you_feed(OWNER)
    assert feed.items == [] and feed.systemic_banners == []
    # Quiet retry: no noisy error or duplicate progress card in user chat.
    assert len(cards.cards) == 1


@pytest.mark.parametrize(
    ("status", "failure_code", "notice_kind", "title"),
    [
        ("failed", None, SystemNoticeKind.HARNESS_UNAVAILABLE, "A worker's turn failed"),
        ("failed", "rate_limited", SystemNoticeKind.RATE_LIMITED, "A worker's turn failed"),
        (
            "incomplete",
            None,
            SystemNoticeKind.HARNESS_UNAVAILABLE,
            "A worker's turn stopped before finishing",
        ),
    ],
)
def test_second_transient_failure_holds_task_stuck_with_grouped_notice(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
    launcher: Launcher,
    status: str,
    failure_code: str | None,
    notice_kind: SystemNoticeKind,
    title: str,
) -> None:
    task = _running(machine, dispatcher)
    assert task.worker_session_id is not None

    # First transient failure consumes the single automatic retry.
    reconciler.on_turn_ended(_turn(task.worker_session_id, status, failure_code=failure_code))
    retried = store.get_task(task.id)
    assert retried is not None and retried.state == S.RUNNING and retried.stall_restart_count == 1
    assert retried.worker_session_id is not None

    # Second transient failure holds the task as STUCK with the grouped notice.
    reconciler.on_turn_ended(_turn(retried.worker_session_id, status, failure_code=failure_code))
    stuck = store.get_task(task.id)
    assert stuck is not None and stuck.state == S.STUCK
    assert stuck.stall_restart_count == 1
    assert stuck.change_summary == title and stuck.blocker_group_key is not None
    assert launcher.launched == [task.id, task.id]
    [notice] = store.list_system_notices(OWNER)[0]
    assert notice.notice_kind == notice_kind and notice.title == title
    [banner] = store.list_needs_you_feed(OWNER).systemic_banners
    assert banner.affected_task_ids == [task.id] and banner.notice_kind == notice_kind


@pytest.mark.parametrize(
    "launch_error",
    [RuntimeError("no live host available"), ValueError("invalid launch config")],
)
def test_failed_transient_auto_retry_relaunch_falls_through_to_stuck(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    launch_error: Exception,
) -> None:
    class _FailingRetryLauncher:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(self, task: TaskLifecycle) -> WorkerLaunchResult:
            del task
            self.calls += 1
            if self.calls == 1:
                return WorkerLaunchResult(worker_session_id=DIRECT_SESSION)
            raise launch_error

    failing_dispatcher = PlainTaskDispatcher(
        machine, store=store, worker_launcher=_FailingRetryLauncher()
    )
    reconciler = OmniOrchestrationReconciler(store, machine, dispatcher=failing_dispatcher)
    task = _running(machine, failing_dispatcher)
    assert task.worker_session_id == DIRECT_SESSION

    reconciler.on_turn_ended(_turn(DIRECT_SESSION, "failed", failure_code="rate_limited"))

    stuck = store.get_task(task.id)
    assert stuck is not None and stuck.state == S.STUCK
    [notice] = store.list_system_notices(OWNER)[0]
    assert notice.notice_kind == SystemNoticeKind.RATE_LIMITED
    [banner] = store.list_needs_you_feed(OWNER).systemic_banners
    assert banner.affected_task_ids == [task.id]


@pytest.mark.parametrize(
    ("failure_code", "expected_state", "expected_kind"),
    [
        ("auth_expired", S.STUCK, SystemNoticeKind.AUTH_EXPIRED),
        ("budget_exhausted", S.PAUSED_BUDGET, SystemNoticeKind.BUDGET_EXHAUSTED),
    ],
)
def test_auth_expired_and_budget_exhausted_never_auto_retry(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
    launcher: Launcher,
    failure_code: str,
    expected_state: TaskLifecycleState,
    expected_kind: SystemNoticeKind,
) -> None:
    task = _running(machine, dispatcher)
    assert task.worker_session_id is not None
    assert task.stall_restart_count == 0
    assert dispatcher.can_launch is True

    reconciler.on_turn_ended(_turn(task.worker_session_id, "failed", failure_code=failure_code))

    held = store.get_task(task.id)
    assert held is not None and held.state == expected_state
    assert held.stall_restart_count == 0
    assert launcher.launched == [task.id]
    [notice] = store.list_system_notices(OWNER)[0]
    assert notice.notice_kind == expected_kind
    [banner] = store.list_needs_you_feed(OWNER).systemic_banners
    assert banner.affected_task_ids == [task.id] and banner.notice_kind == expected_kind
    if expected_kind is SystemNoticeKind.AUTH_EXPIRED:
        assert banner.action_label == "Sign in"
        assert banner.action_url == "/settings/integrations"
        assert "/settings/integrations" in banner.message
        assert "ssh" not in banner.message.lower()
        assert "certificate" not in banner.message.lower()


@pytest.mark.parametrize(
    ("status", "failure_code", "notice_kind", "title"),
    [
        ("failed", None, SystemNoticeKind.HARNESS_UNAVAILABLE, "A worker's turn failed"),
        (
            "failed",
            "auth_expired",
            SystemNoticeKind.AUTH_EXPIRED,
            "Sign-in required to continue",
        ),
        (
            "incomplete",
            None,
            SystemNoticeKind.HARNESS_UNAVAILABLE,
            "A worker's turn stopped before finishing",
        ),
    ],
)
def test_a_failed_or_incomplete_turn_is_surfaced_not_silently_stuck(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    status: str,
    failure_code: str | None,
    notice_kind: SystemNoticeKind,
    title: str,
) -> None:
    # Without a worker launcher, failed/incomplete turns surface STUCK immediately.
    bare = PlainTaskDispatcher(machine, store=store)
    reconciler = OmniOrchestrationReconciler(store, machine, dispatcher=bare)
    task = machine.create_task(
        owner_user_id=OWNER,
        agent_id=AGENT,
        project_id=nonsecret_uuid4_hex(),
        title="Fix the build",
        requester_session_id=nonsecret_uuid4_hex(),
    )
    bare.dispatch(task.id, worker_session_id=DIRECT_SESSION)
    reconciler.on_turn_ended(_turn(DIRECT_SESSION, status, failure_code=failure_code))
    stuck = store.get_task(task.id)
    assert stuck is not None and stuck.state == S.STUCK
    assert stuck.change_summary == title and stuck.blocker_group_key is not None
    [notice] = store.list_system_notices(OWNER)[0]
    assert notice.notice_kind == notice_kind and notice.title == title
    [banner] = store.list_needs_you_feed(OWNER).systemic_banners
    assert banner.affected_task_ids == [task.id] and banner.notice_kind == notice_kind
    if notice_kind is SystemNoticeKind.AUTH_EXPIRED:
        assert banner.action_label == "Sign in"
        assert banner.action_url == "/settings/integrations"
        assert "/settings/integrations" in banner.message
        assert "ssh" not in banner.message.lower()
        assert "certificate" not in banner.message.lower()


# --- Host restarts ----------------------------------------------------------------


def test_a_host_restart_holds_then_resumes_its_tasks(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
    launcher: Launcher,
) -> None:
    first = _running(machine, dispatcher, "Fix the build")
    second = _running(machine, dispatcher, "Write the release notes")
    for task in (first, second):
        assert task.worker_session_id is not None
        reconciler.on_runner_disconnected(task.worker_session_id, HOST_A)

    assert _state(store, first) == _state(store, second) == HOST_OFFLINE_HOLD_STATE
    [banner] = store.list_needs_you_feed(OWNER).systemic_banners
    assert banner.group_key == f"host_offline:{HOST_A}"
    assert banner.notice_kind == SystemNoticeKind.HOST_OFFLINE
    assert banner.affected_count == 2

    reconciler.on_host_reconnected(HOST_A)

    for task in (first, second):
        resumed = store.get_task(task.id)
        assert resumed is not None and resumed.state == S.RUNNING
        assert resumed.blocker_group_key is None
        assert resumed.worker_session_id != task.worker_session_id
    feed = store.list_needs_you_feed(OWNER)
    assert feed.items == [] and feed.systemic_banners == []
    assert store.list_system_notices(OWNER)[0] == []
    # Each task launched once to start and once more to resume.
    assert sorted(launcher.launched) == sorted([first.id, second.id] * 2)
    reconciler.on_host_reconnected(HOST_A)  # A second reconnect finds nothing to do.
    assert len(launcher.launched) == 4


# --- Permission prompts -----------------------------------------------------------


def test_a_worker_prompt_bubbles_to_needs_you_and_back(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
    cards: Cards,
) -> None:
    task = _running(machine, dispatcher)
    session = task.worker_session_id
    assert session is not None

    reconciler.on_permission_prompt_changed(session, "p1", True, {"tool": "bash"})
    reconciler.on_permission_prompt_changed(session, "p1", True, {"tool": "bash"})
    reconciler.on_permission_prompt_changed(session, "p2", True, {"kind": "question"})

    items = store.list_needs_you_feed(OWNER).items
    assert sorted((i.prompt_ref, i.item_kind) for i in items) == [
        ("p1", NeedsYouItemKind.APPROVAL),
        ("p2", NeedsYouItemKind.QUESTION),
    ]
    for item in items:
        assert item.task_id == task.id and item.session_id == session
        assert item.requester_session_id == task.requester_session_id
    assert _state(store, task) == S.WAITING_ON_USER
    assert cards.cards[-1].state == S.WAITING_ON_USER

    reconciler.on_permission_prompt_changed(session, "p1", False)
    assert _state(store, task) == S.WAITING_ON_USER  # p2 is still open.
    reconciler.on_permission_prompt_changed(session, "p2", False)
    assert store.list_needs_you_feed(OWNER).items == []
    assert _state(store, task) == S.RUNNING
    assert cards.cards[-1].state == S.RUNNING


# --- Stall backstop ---------------------------------------------------------------


def test_a_stalled_task_is_restarted_once_then_marked_stuck(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
    launcher: Launcher,
) -> None:
    task = _running(machine, dispatcher)
    assert reconciler.reconcile_once(now=START).scanned == 0  # Not stalled yet.

    first = reconciler.reconcile_once(now=LATER)
    assert first.restarted_task_ids == [task.id] and first.stuck_task_ids == []
    assert _state(store, task) == S.RUNNING and launcher.launched == [task.id, task.id]

    second = reconciler.reconcile_once(now=LATER)
    assert second.restarted_task_ids == [] and second.stuck_task_ids == [task.id]
    assert _state(store, task) == S.STUCK
    [notice] = store.list_system_notices(OWNER)[0]
    assert notice.notice_kind == STALLED_NOTICE_KIND
    assert notice.group_key == f"stalled:{AGENT}"

    third = reconciler.reconcile_once(now=LATER)
    assert third.scanned == 0 and len(launcher.launched) == 2


def test_the_stall_restart_count_survives_a_new_reconciler(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    launcher: Launcher,
) -> None:
    task = _running(machine, dispatcher)
    first = OmniOrchestrationReconciler(store, machine, dispatcher=dispatcher)
    assert first.reconcile_once(now=LATER).restarted_task_ids == [task.id]
    restarted = store.get_task(task.id)
    assert restarted is not None and restarted.stall_restart_count == 1

    # A server restart builds a fresh reconciler; the count on the row still applies.
    second = OmniOrchestrationReconciler(store, machine, dispatcher=dispatcher)
    report = second.reconcile_once(now=LATER)
    assert report.restarted_task_ids == [] and report.stuck_task_ids == [task.id]
    assert _state(store, task) == S.STUCK and launcher.launched == [task.id, task.id]


def test_without_a_launcher_a_stalled_task_goes_straight_to_stuck(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    bare = PlainTaskDispatcher(machine, store=store)
    reconciler = OmniOrchestrationReconciler(store, machine, dispatcher=bare)
    task = machine.create_task(
        owner_user_id=OWNER, agent_id=AGENT, project_id=nonsecret_uuid4_hex(), title="Tidy up"
    )
    bare.dispatch(task.id, worker_session_id=DIRECT_SESSION)
    report = reconciler.reconcile_once(now=LATER)
    assert report.stuck_task_ids == [task.id] and _state(store, task) == S.STUCK


def test_failed_stall_restart_marks_task_stuck_with_retry_notice(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    """When a stall restart fails to launch, reconcile_once surfaces STUCK instead of crashing."""

    class _FailingRestartLauncher:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(self, task: TaskLifecycle) -> WorkerLaunchResult:
            del task
            self.calls += 1
            if self.calls == 1:
                return WorkerLaunchResult(worker_session_id=DIRECT_SESSION)
            raise RuntimeError("no live host available for restart")

    failing_launcher = _FailingRestartLauncher()
    failing_dispatcher = PlainTaskDispatcher(
        machine, store=store, worker_launcher=failing_launcher
    )
    reconciler = OmniOrchestrationReconciler(store, machine, dispatcher=failing_dispatcher)
    task = machine.create_task(
        owner_user_id=OWNER, agent_id=AGENT, project_id=nonsecret_uuid4_hex(), title="Stalled job"
    )
    failing_dispatcher.dispatch(task.id)
    assert _state(store, task) == S.RUNNING

    report = reconciler.reconcile_once(now=LATER)
    assert report.restarted_task_ids == []
    assert report.stuck_task_ids == [task.id]
    assert _state(store, task) == S.STUCK
    notices, _ = store.list_system_notices(OWNER)
    assert any(n.action_kind == NoticeActionKind.BULK_UNBLOCK for n in notices)


# --- Factory runtime wiring -------------------------------------------------------


@pytest.fixture
def runtime(db_uri: str) -> Iterator[FactoryRuntime]:
    factory = FactoryRuntime(
        db_uri,
        enabled_for=lambda _owner_id: True,
        may_be_enabled=lambda: True,
        access_provider=SqlProjectShareProvider(db_uri),
    )
    yield factory
    factory.close()


def test_the_runtime_drives_the_reconciler_as_an_extension(
    db_uri: str,
    runtime: FactoryRuntime,
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    dispatcher: PlainTaskDispatcher,
    reconciler: OmniOrchestrationReconciler,
) -> None:
    project_id = uuid.uuid4().hex
    SqlAlchemyProjectStore(db_uri).create(project_id, "Board", OWNER)
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project_id, actor_user_id=OWNER, changes={"enabled": True}
    )
    runtime.register_extension(reconciler)
    assert reconciler in runtime.extensions.list_extensions()

    task = _running(machine, dispatcher)
    session = task.worker_session_id
    assert session is not None
    runtime.permission_prompt_changed(session, "p1", True, {"tool": "bash"})
    assert _state(store, task) == S.WAITING_ON_USER
    runtime.permission_prompt_changed(session, "p1", False)
    runtime.runner_disconnected(session, HOST_A)
    assert _state(store, task) == HOST_OFFLINE_HOLD_STATE
    runtime.host_reconnected(HOST_A)
    resumed = store.get_task(task.id)
    assert resumed is not None and resumed.state == S.RUNNING
    assert resumed.worker_session_id is not None

    conversation = Conversation(
        id=resumed.worker_session_id,
        root_conversation_id=resumed.worker_session_id,
        created_at=0,
        updated_at=0,
        project_id=project_id,
    )
    runtime.turn_end(conversation, OWNER, "completed")
    assert _state(store, task) == S.DONE
