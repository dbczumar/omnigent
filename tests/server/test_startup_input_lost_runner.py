"""A saved message whose host lost its runner before sending stays queued for a while.

A host restart (an update, say) takes its runners with it; the first message then
failed for good although the host was back seconds later.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.entities import MessageData, NewConversationItem
from omnigent.errors import RUNNER_LOST_DETAIL, ErrorCode, OmnigentError, WrongReplicaError
from omnigent.server import startup_inputs
from omnigent.server.feature_flags import Feature, FeatureFlags
from omnigent.server.host_registry import HostRegistry
from omnigent.server.routes._sessions.common import _session_sandbox_status_cache
from omnigent.server.schemas import SessionEventInput
from omnigent.server.startup_inputs import ManagedStartupInputs, StartupInputContext
from omnigent.stores.conversation_store import PENDING_INPUT_RESPONSE_ID
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.polling import poll_until_async

RUNNER = "runner-1"
HOST = "e" * 32


def _rig(db_uri: str) -> tuple[SqlAlchemyConversationStore, ManagedStartupInputs, Any, Any]:
    store = SqlAlchemyConversationStore(db_uri)
    session = store.create_conversation(
        agent_id=uuid.uuid4().hex, runner_id=RUNNER, host_id=HOST, workspace="/workspace"
    )
    [item] = store.append(
        session.id,
        [
            NewConversationItem(
                type="message",
                response_id=PENDING_INPUT_RESPONSE_ID,
                status="in_progress",
                data=MessageData(role="user", content=[{"type": "input_text", "text": "Hi"}]),
            )
        ],
    )
    app = SimpleNamespace(
        state=SimpleNamespace(
            tunnel_registry={RUNNER: object()},
            feature_flags=FeatureFlags(frozenset({Feature.SAVED_MESSAGE_DELIVERY})),
        )
    )
    return store, ManagedStartupInputs(store, HostRegistry()), app, (session.id, item)


def _runner_lost(
    store: SqlAlchemyConversationStore, sent: list[str], failures: int, *, then_unbound: int = 0
) -> Any:
    """Lose the runner *failures* times, then find no runner *then_unbound* times."""

    async def dispatch(
        context: StartupInputContext, session_id: str, event: SessionEventInput
    ) -> dict[str, bool | str]:
        if len(sent) < failures:
            sent.append("lost")
            raise OmnigentError(
                "The runner is unreachable. Reconnect the host and retry your message.",
                code=ErrorCode.RUNNER_UNAVAILABLE,
                details={RUNNER_LOST_DETAIL: True},
            )
        if len(sent) < failures + then_unbound:
            sent.append("unbound")
            raise OmnigentError("No runner bound for session", code=ErrorCode.RUNNER_UNAVAILABLE)
        assert await context.claim(store, session_id)
        sent.append(event.data["content"][0]["text"])
        return {"queued": True}

    return dispatch


def _errors(store: SqlAlchemyConversationStore, session_id: str) -> list[Any]:
    return [item for item in store.list_items(session_id).data if item.type == "error"]


@pytest.mark.asyncio
async def test_the_message_waits_for_the_runner_and_then_goes_out(db_uri: str) -> None:
    store, inputs, app, (session_id, item) = _rig(db_uri)
    sent: list[str] = []
    inputs.dispatch = _runner_lost(store, sent, failures=1)
    try:
        await inputs._deliver_scoped(app, session_id, item)
        assert [i.status for i in store.list_pending_inputs(session_id)] == ["in_progress"]
        assert _errors(store, session_id) == []
        # The chat says it waits for the host instead of showing Working.
        assert _session_sandbox_status_cache[session_id].stage == "reconnecting"

        await inputs._deliver_scoped(app, session_id, item)
        assert sent == ["lost", "Hi"]
        assert _errors(store, session_id) == []
        assert session_id not in _session_sandbox_status_cache
    finally:
        await inputs.shutdown()


@pytest.mark.asyncio
async def test_the_message_fails_once_the_runner_stays_lost(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(startup_inputs, "_LOST_RUNNER_WAIT_S", 0.0)
    store, inputs, app, (session_id, item) = _rig(db_uri)
    inputs.dispatch = _runner_lost(store, [], failures=1)
    try:
        await inputs._deliver_scoped(app, session_id, item)
        [failed] = store.list_pending_inputs(session_id)
        assert failed.status == "failed"
        [error] = _errors(store, session_id)
        assert error.data.code == "startup_input_failed"
    finally:
        await inputs.shutdown()


@pytest.mark.asyncio
async def test_a_host_still_coming_back_keeps_the_message_waiting(db_uri: str) -> None:
    store, inputs, app, (session_id, item) = _rig(db_uri)
    sent: list[str] = []
    inputs.dispatch = _runner_lost(store, sent, failures=1, then_unbound=1)
    try:
        for _ in range(3):
            await inputs._deliver_scoped(app, session_id, item)
        assert sent == ["lost", "unbound", "Hi"]
        assert _errors(store, session_id) == []
        assert session_id not in _session_sandbox_status_cache
    finally:
        await inputs.shutdown()


@pytest.mark.asyncio
async def test_the_waiting_line_ends_on_time_when_nothing_tries_again(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(startup_inputs, "_LOST_RUNNER_WAIT_S", 0.05)
    store, inputs, app, (session_id, item) = _rig(db_uri)
    inputs.dispatch = _runner_lost(store, [], failures=5)
    try:
        await inputs._deliver_scoped(app, session_id, item)
        assert _session_sandbox_status_cache[session_id].stage == "reconnecting"
        await poll_until_async(
            lambda: session_id not in _session_sandbox_status_cache, timeout_s=1
        )
        # The host came back too late: the next try fails the message.
        await inputs._deliver_scoped(app, session_id, item)
        assert [i.status for i in store.list_pending_inputs(session_id)] == ["failed"]
    finally:
        await inputs.shutdown()


@pytest.mark.asyncio
async def test_the_waiting_line_ends_when_the_message_is_no_longer_waiting(db_uri: str) -> None:
    store, inputs, app, (session_id, item) = _rig(db_uri)
    inputs.dispatch = _runner_lost(store, [], failures=5)
    try:
        await inputs._deliver_scoped(app, session_id, item)
        assert _session_sandbox_status_cache[session_id].stage == "reconnecting"
        store.transition_pending_input(
            session_id,
            item.id,
            expected="in_progress",
            status="failed",
            created_at=item.created_at,
        )
        await inputs._deliver_scoped(app, session_id, item)
        assert session_id not in _session_sandbox_status_cache
    finally:
        await inputs.shutdown()


@pytest.mark.asyncio
async def test_a_runner_on_another_replica_keeps_the_message_queued(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Past the lost-runner wait: the replica holding the host delivers it once the host is there.
    monkeypatch.setattr(startup_inputs, "_LOST_RUNNER_WAIT_S", 0.0)
    store, inputs, app, (session_id, item) = _rig(db_uri)

    async def elsewhere(*_: Any) -> dict[str, bool | str]:
        raise WrongReplicaError("session runner is on another replica", host_id=HOST)

    inputs.dispatch = elsewhere
    try:
        for _ in range(2):
            await inputs._deliver_scoped(app, session_id, item)
        assert [i.status for i in store.list_pending_inputs(session_id)] == ["in_progress"]
        assert _errors(store, session_id) == []
    finally:
        await inputs.shutdown()


async def _on_another_replica(*_: Any) -> dict[str, bool | str]:
    raise WrongReplicaError("session runner is on another replica", host_id=HOST)


@pytest.mark.asyncio
async def test_a_runner_on_another_replica_fails_the_message_after_the_longer_wait(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(startup_inputs, "_MOVED_RUNNER_WAIT_S", 0.0)
    store, inputs, app, (session_id, item) = _rig(db_uri)
    inputs.dispatch = _on_another_replica
    try:
        await inputs._deliver_scoped(app, session_id, item)
        [failed] = store.list_pending_inputs(session_id)
        assert failed.status == "failed"
    finally:
        await inputs.shutdown()


@pytest.mark.asyncio
async def test_a_host_back_from_another_replica_gets_the_whole_wait_for_its_runner(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(startup_inputs, "_LOST_RUNNER_WAIT_S", 0.05)
    store, inputs, app, (session_id, item) = _rig(db_uri)
    inputs.dispatch = _on_another_replica
    try:
        await inputs._deliver_scoped(app, session_id, item)
        await asyncio.sleep(0.1)
        sent: list[str] = []
        inputs.dispatch = _runner_lost(store, sent, failures=1)
        await inputs._deliver_scoped(app, session_id, item)
        assert [i.status for i in store.list_pending_inputs(session_id)] == ["in_progress"]
        await inputs._deliver_scoped(app, session_id, item)
        assert sent == ["lost", "Hi"]
        assert _errors(store, session_id) == []
    finally:
        await inputs.shutdown()
