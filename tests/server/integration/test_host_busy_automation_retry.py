"""A busy host's timed-out settings check is retried, through the real app and stores.

The path covered is the one a fired run takes in production: the prompt is accepted, the
session's turn then fails with the timed-out code, and the failure reaches the store
through ``_publish_status``. The launch step never sees the code, so it isn't covered.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI

from omnigent.harnesses.claude_native.settings_validation import (
    CallerSettingsError,
    CallerSettingsErrorReason,
)
from omnigent.runner.native.orchestration import _native_terminal_start_error_response
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server import session_live_state
from omnigent.server.app import create_app
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.server.routes._sessions.helpers import _native_terminal_failure_from_runner_response
from omnigent.server.routes.scheduled_tasks import _host_busy_retries_on
from omnigent.server.routes.sessions import _publish_status
from omnigent.server.scheduled.dispatch_scheduler import StartupLease
from omnigent.server.scheduled.fire import ClaimedRunExecutor, FireDeps
from omnigent.server.scheduled.schedule import (
    occurrence_host_id,
    retry_attempt,
    scheduled_trigger_key,
)
from omnigent.server.schemas import ErrorDetail
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.comment_store.sqlalchemy_store import SqlAlchemyCommentStore
from omnigent.stores.conversation_store import SCHEDULED_TASK_ACTIVITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server.helpers import create_test_agent

_HOST_ID = uuid.uuid5(uuid.NAMESPACE_DNS, "busy-host").hex
_LEASE_SECONDS = 120
_TIMED_OUT = "harness_check_timed_out"


@pytest.fixture
def scheduled_app(runtime_init: None, db_uri: str, tmp_path: Path) -> Iterator[FastAPI]:
    """The app as the server builds it, with the scheduled-task store wired to live state."""
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    app = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        comment_store=SqlAlchemyCommentStore(db_uri),
        scheduled_task_store=SqlAlchemyScheduledTaskStore(db_uri),
    )
    yield app
    session_live_state.configure(None)


def _set_busy_retries(app: FastAPI, enabled: bool) -> None:
    features = "automation_host_busy_retries" if enabled else "-automation_host_busy_retries"
    app.state.feature_flags = resolve_feature_flags({"OMNIGENT_FEATURES": features})


async def _create_agent(app: FastAPI) -> str:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        return (await create_test_agent(client))["id"]


def _claim_first_occurrence(
    store: SqlAlchemyScheduledTaskStore,
    agent_id: str,
    *,
    max_retries: int = 0,
    next_in_s: int = 3600,
):
    """Claim the task's first occurrence; the next one is due *next_in_s* later."""
    # A minutely rule makes the first occurrence due within a minute.
    store.configure_dispatch(True)
    created = store.create(
        uuid.uuid4().hex,
        "nightly",
        "do the thing",
        "FREQ=MINUTELY",
        None,
        agent_id,
        "UTC",
        workspace=str(Path("/repo")),
        host_id=_HOST_ID,
        max_retries=max_retries,
    )
    task = store.get(created.id)
    assert task is not None and task.next_run_at is not None
    run = store.claim_scheduled_run(
        task,
        now=task.next_run_at,
        next_run_at=task.next_run_at + next_in_s,
        host_id=occurrence_host_id(task, scheduled_trigger_key(task.next_run_at)),
        lease_seconds=_LEASE_SECONDS,
    )
    assert run is not None
    return task, run


def _executor(app: FastAPI, db_uri: str, dispatch) -> ClaimedRunExecutor:
    deps = FireDeps(
        scheduled_task_store=SqlAlchemyScheduledTaskStore(db_uri),
        agent_store=SqlAlchemyAgentStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        permission_store=None,
        host_store=None,
        host_registry=None,
        app_state=app.state,
    )
    return ClaimedRunExecutor(deps, launch_dispatch=dispatch)


async def _accept_prompt(conv, scheduled) -> None:
    """The launch step succeeds: the prompt is delivered and the run goes to running."""


async def _start(app: FastAPI, db_uri: str, store, task, run) -> None:
    lease = StartupLease(store, run, now=lambda: task.next_run_at, lease_seconds=_LEASE_SECONDS)
    await _executor(app, db_uri, _accept_prompt).fire(task, lease)


async def _start_retry(app: FastAPI, db_uri: str, store, retry) -> None:
    """Claim a waiting retry when it's due and start it; the claim must not be cancelled."""
    claim = store.claim_pending_run(retry, now=retry.scheduled_at, lease_seconds=_LEASE_SECONDS)
    assert claim is not None
    lease = StartupLease(
        store, claim[1], now=lambda: retry.scheduled_at, lease_seconds=_LEASE_SECONDS
    )
    await _executor(app, db_uri, _accept_prompt).fire(claim[0], lease)


def _busy_turn_error(conversation_id: str) -> ErrorDetail:
    """The failure a session's turn carries when its settings check timed out.

    Built the way the runner builds it and the server reads it back.
    """
    response = _native_terminal_start_error_response(
        CallerSettingsError(CallerSettingsErrorReason.VALIDATION_TIMED_OUT),
        "Claude",
        session_id=conversation_id,
    )
    body = json.loads(response.body)
    outcome = _native_terminal_failure_from_runner_response(
        httpx.Response(response.status_code, json=body), display_name="Claude"
    )
    return ErrorDetail(code=outcome.error.code, message=outcome.error.message)


def _fail_turn(conversation_id: str) -> None:
    """The session's turn fails with the timed-out code, published as the relay does."""
    _publish_status(conversation_id, "running")
    _publish_status(conversation_id, "failed", error=_busy_turn_error(conversation_id))


def _wait_until(check: Callable[[], bool], timeout_s: float = 10.0) -> None:
    """The run's write lands on the live-state executor, so poll the store for it."""
    deadline = time.monotonic() + timeout_s
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("the run did not settle in time")
        time.sleep(0.02)


def _runs_with(store: SqlAlchemyScheduledTaskStore, task_id: str, status: str) -> list:
    return [r for r in store.list_runs(task_id)[0] if r.status == status]


def _in_order(store: SqlAlchemyScheduledTaskStore, task_id: str) -> list:
    return sorted(store.list_runs(task_id)[0], key=lambda r: r.scheduled_at)


@pytest.mark.asyncio
async def test_live_busy_turn_failure_is_retried_a_minute_later_and_the_retry_succeeds(
    scheduled_app: FastAPI, db_uri: str
) -> None:
    """Max retries 0: a timed-out check that fails a live turn is retried within two minutes."""
    _set_busy_retries(scheduled_app, True)
    store = SqlAlchemyScheduledTaskStore(db_uri)
    task, run = _claim_first_occurrence(store, await _create_agent(scheduled_app))

    await _start(scheduled_app, db_uri, store, task, run)
    [running] = _runs_with(store, task.id, "running")
    _fail_turn(running.conversation_id)
    _wait_until(lambda: bool(_runs_with(store, task.id, "failed")))

    [failed] = _runs_with(store, task.id, "failed")
    assert failed.error_code == _TIMED_OUT
    [retry] = store.list_pending_runs()
    assert 0 < retry.scheduled_at - failed.finished_at <= 120
    # Nothing is shown to the owner while the retry waits.
    assert store.list_inbox_failures(owner_user_id=None, include_host_busy=True)[0] == []

    await _start_retry(scheduled_app, db_uri, store, retry)
    [retried] = _runs_with(store, task.id, "running")
    _publish_status(retried.conversation_id, "running")
    _publish_status(retried.conversation_id, "idle", turn_completed=True)
    _wait_until(lambda: bool(_runs_with(store, task.id, "succeeded")))

    assert [r.status for r in _in_order(store, task.id)] == ["failed", "succeeded"]
    assert store.list_inbox_failures(owner_user_id=None, include_host_busy=True)[0] == []


@pytest.mark.asyncio
async def test_live_retry_that_is_busy_too_is_the_one_plain_failure(
    scheduled_app: FastAPI, db_uri: str
) -> None:
    """Both tries time out on live turns: the run ends failed once, with one inbox notice."""
    _set_busy_retries(scheduled_app, True)
    store = SqlAlchemyScheduledTaskStore(db_uri)
    task, run = _claim_first_occurrence(store, await _create_agent(scheduled_app))

    await _start(scheduled_app, db_uri, store, task, run)
    [running] = _runs_with(store, task.id, "running")
    _fail_turn(running.conversation_id)
    _wait_until(lambda: bool(_runs_with(store, task.id, "failed")))
    [retry] = store.list_pending_runs()

    await _start_retry(scheduled_app, db_uri, store, retry)
    [retried] = _runs_with(store, task.id, "running")
    _fail_turn(retried.conversation_id)
    _wait_until(lambda: len(_runs_with(store, task.id, "failed")) == 2)

    assert store.list_pending_runs() == []
    assert store.list_latest_runs_for_tasks([task.id])[task.id].status == "failed"
    [failure], _ = store.list_inbox_failures(owner_user_id=None, include_host_busy=True)
    assert failure.error_code == _TIMED_OUT
    assert failure.reason.startswith("The host was too busy to check Claude's settings")


@pytest.mark.asyncio
async def test_live_busy_retry_then_max_retries_applies_to_later_tries(
    scheduled_app: FastAPI, db_uri: str
) -> None:
    """Max retries 1: the first busy failure's free retry, then one ordinary retry that's kept.

    The ordinary retry is claimed rather than cancelled, and the third busy failure ends
    the run with one inbox notice.
    """
    _set_busy_retries(scheduled_app, True)
    store = SqlAlchemyScheduledTaskStore(db_uri)
    task, run = _claim_first_occurrence(store, await _create_agent(scheduled_app), max_retries=1)

    await _start(scheduled_app, db_uri, store, task, run)
    [running] = _runs_with(store, task.id, "running")
    _fail_turn(running.conversation_id)
    _wait_until(lambda: len(_runs_with(store, task.id, "failed")) == 1)
    [free_retry] = store.list_pending_runs()

    await _start_retry(scheduled_app, db_uri, store, free_retry)
    [second] = _runs_with(store, task.id, "running")
    _fail_turn(second.conversation_id)
    _wait_until(lambda: len(_runs_with(store, task.id, "failed")) == 2)
    [ordinary_retry] = store.list_pending_runs()

    await _start_retry(scheduled_app, db_uri, store, ordinary_retry)
    [third] = _runs_with(store, task.id, "running")
    _fail_turn(third.conversation_id)
    _wait_until(lambda: len(_runs_with(store, task.id, "failed")) == 3)

    assert store.list_pending_runs() == []
    [failure], _ = store.list_inbox_failures(owner_user_id=None, include_host_busy=True)
    assert failure.error_code == _TIMED_OUT


@pytest.mark.asyncio
async def test_live_busy_retry_is_skipped_when_the_next_occurrence_is_within_a_minute(
    scheduled_app: FastAPI, db_uri: str
) -> None:
    """The next occurrence runs the prompt anyway, so no free retry is recorded."""
    _set_busy_retries(scheduled_app, True)
    store = SqlAlchemyScheduledTaskStore(db_uri)
    task, run = _claim_first_occurrence(store, await _create_agent(scheduled_app), next_in_s=30)

    await _start(scheduled_app, db_uri, store, task, run)
    [running] = _runs_with(store, task.id, "running")
    _fail_turn(running.conversation_id)
    _wait_until(lambda: bool(_runs_with(store, task.id, "failed")))

    # The next occurrence may be pending; no retry of this one may be.
    assert [r for r in store.list_pending_runs() if retry_attempt(r.trigger_key) > 0] == []


@pytest.mark.asyncio
async def test_live_busy_turn_failure_is_not_retried_once_the_agent_worked_on_the_run(
    scheduled_app: FastAPI, db_uri: str
) -> None:
    """The prompt may already have reached the agent, so a retry would send it twice."""
    _set_busy_retries(scheduled_app, True)
    store = SqlAlchemyScheduledTaskStore(db_uri)
    task, run = _claim_first_occurrence(store, await _create_agent(scheduled_app), max_retries=1)

    await _start(scheduled_app, db_uri, store, task, run)
    [running] = _runs_with(store, task.id, "running")
    SqlAlchemyConversationStore(db_uri).set_labels(
        running.conversation_id, {SCHEDULED_TASK_ACTIVITY_LABEL_KEY: running.id}
    )
    _fail_turn(running.conversation_id)
    _wait_until(lambda: bool(_runs_with(store, task.id, "failed")))

    assert store.list_pending_runs() == []
    assert [r.error_code for r in _runs_with(store, task.id, "failed")] == [_TIMED_OUT]


@pytest.mark.asyncio
async def test_live_busy_turn_failure_with_the_flag_off_is_not_retried(
    scheduled_app: FastAPI, db_uri: str
) -> None:
    """Flag off keeps the old behavior even with retries set: no retry, not in the inbox."""
    _set_busy_retries(scheduled_app, False)
    store = SqlAlchemyScheduledTaskStore(db_uri)
    task, run = _claim_first_occurrence(store, await _create_agent(scheduled_app), max_retries=1)

    await _start(scheduled_app, db_uri, store, task, run)
    [running] = _runs_with(store, task.id, "running")
    _fail_turn(running.conversation_id)
    _wait_until(lambda: bool(_runs_with(store, task.id, "failed")))

    assert store.list_pending_runs() == []
    assert [r.error_code for r in _runs_with(store, task.id, "failed")] == [_TIMED_OUT]
    assert store.list_inbox_failures(owner_user_id=None)[0] == []


@pytest.mark.asyncio
async def test_live_busy_turn_failure_still_ends_the_run_when_the_flag_cannot_be_read(
    scheduled_app: FastAPI, db_uri: str
) -> None:
    _set_busy_retries(scheduled_app, True)
    scheduled_app.state.feature_flags = Mock(
        enabled=Mock(side_effect=RuntimeError("flag service unavailable"))
    )
    store = SqlAlchemyScheduledTaskStore(db_uri)
    task, run = _claim_first_occurrence(store, await _create_agent(scheduled_app))

    await _start(scheduled_app, db_uri, store, task, run)
    [running] = _runs_with(store, task.id, "running")
    _fail_turn(running.conversation_id)
    _wait_until(lambda: bool(_runs_with(store, task.id, "failed")))

    assert store.list_pending_runs() == []
    assert [r.error_code for r in _runs_with(store, task.id, "failed")] == [_TIMED_OUT]


def test_inbox_busy_flag_reads_fail_closed() -> None:
    """The inbox lists busy failures only when the flag is on, and an unreadable flag is off."""
    on = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(feature_flags=Mock())))
    on.app.state.feature_flags.enabled.return_value = True
    assert _host_busy_retries_on(on) is True
    broken = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(feature_flags=Mock(enabled=Mock(side_effect=RuntimeError())))
        )
    )
    assert _host_busy_retries_on(broken) is False
