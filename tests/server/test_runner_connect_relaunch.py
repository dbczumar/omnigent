"""A launched runner that never connects is relaunched once before its session fails.

Drives the real server app. A fake host acknowledges every launch, but no runner ever
connects. The launch goes through the host launch path that arms the connect watchdog,
and the bound is shortened on the module watchdog so the expiry lands in fractions of a
second rather than two minutes.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from asgiref.testing import ApplicationCommunicator
from fastapi import FastAPI

from omnigent.server.routes._sessions.helpers import (
    RUNNER_AUTO_RELAUNCHED_NOTICE_CODE,
    _last_task_error_from_labels,
)
from omnigent.server.routes.sessions import _intentional_stop_sessions, _launch_runner_on_host
from omnigent.server.runner_connect_watchdog import (
    RUNNER_AUTO_RELAUNCH_LABEL_KEY,
    runner_connect_watchdog,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.budgets import budget
from tests.server.integration.test_session_host_launch import (
    _HOST_ID,
    _connect_host,
    _host_app,
    _inline_launch_session,
    _serve_launches_until_cancelled,
)

pytestmark = pytest.mark.asyncio

_SHORT_BOUND_S = 0.3
_FAILED_TO_START = "runner_failed_to_start"


async def _wait_until(predicate: Any, what: str) -> None:
    """Poll until *predicate* holds, failing the test if it never does."""
    deadline = time.monotonic() + budget(10.0)
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def _error_codes(store: SqlAlchemyConversationStore, session_id: str) -> list[str]:
    """The codes of the session's error items, oldest first."""
    items = store.list_items(session_id, limit=100).data
    return [item.data.code for item in items if item.type == "error"]


def _failure(store: SqlAlchemyConversationStore, session_id: str) -> dict[str, str] | None:
    conv = store.get_conversation(session_id)
    assert conv is not None
    return _last_task_error_from_labels(conv.labels)


async def _create_host_session(
    client: httpx.AsyncClient, store: SqlAlchemyConversationStore, comm: ApplicationCommunicator
) -> str:
    """Create a host-bound session; its inline create does not arm the connect watchdog."""
    session = await _inline_launch_session(client, comm)
    return session["id"]


async def _launch_armed(
    app: FastAPI,
    store: SqlAlchemyConversationStore,
    session_id: str,
    comm: ApplicationCommunicator,
    served: list[Any],
) -> str:
    """Launch the session's runner through the watchdog-arming path, answered by the host.

    :returns: The launched runner's id.
    """
    conv = store.get_conversation(session_id)
    assert conv is not None
    registry = app.state.host_registry
    responder = asyncio.create_task(_serve_launches_until_cancelled(comm, served))
    try:
        attempt = await _launch_runner_on_host(conv, store, registry, registry.get(_HOST_ID))
    finally:
        responder.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await responder
    assert attempt.acknowledged, attempt
    return attempt.runner_id


async def _disconnect(comm: ApplicationCommunicator) -> None:
    await comm.send_input({"type": "websocket.disconnect", "code": 1000})
    await comm.wait(timeout=budget(5.0))


async def test_a_launch_that_never_connects_is_relaunched_once_then_fails(
    runtime_init: None,
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner_connect_watchdog, "_bound_s", _SHORT_BOUND_S)
    app = _host_app(db_uri, tmp_path)
    store = SqlAlchemyConversationStore(db_uri)
    comm = await _connect_host(app)
    served: list[Any] = []
    responder: asyncio.Task[None] | None = None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        try:
            session_id = await _create_host_session(client, store, comm)
            # The explicit launch is the first; the watchdog's relaunch is the second.
            await _launch_armed(app, store, session_id, comm, served)
            responder = asyncio.create_task(_serve_launches_until_cancelled(comm, served))
            await _wait_until(lambda: _failure(store, session_id) is not None, "the failure")
            # Give a further expiry every chance to fire; none may relaunch again.
            await asyncio.sleep(_SHORT_BOUND_S * 3)
        finally:
            if responder is not None:
                responder.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await responder
            await _disconnect(comm)

    # The explicit launch and exactly one relaunch reached the host.
    assert len(served) == 2
    conv = store.get_conversation(session_id)
    assert conv is not None
    assert conv.labels[RUNNER_AUTO_RELAUNCH_LABEL_KEY] == conv.runner_id
    failure = _failure(store, session_id)
    assert failure is not None
    assert failure["code"] == _FAILED_TO_START
    assert failure["message"].endswith("Restart it, or pick another host.")
    # The person sees the automatic retry in the session's own history.
    assert _error_codes(store, session_id) == [RUNNER_AUTO_RELAUNCHED_NOTICE_CODE]


async def test_a_stopped_session_whose_runner_never_connects_is_not_relaunched(
    runtime_init: None,
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner_connect_watchdog, "_bound_s", _SHORT_BOUND_S)
    app = _host_app(db_uri, tmp_path)
    store = SqlAlchemyConversationStore(db_uri)
    comm = await _connect_host(app)
    served: list[Any] = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        try:
            session_id = await _create_host_session(client, store, comm)
            runner_id = await _launch_armed(app, store, session_id, comm, served)
            # The user stops the session while its launched runner is still connecting.
            _intentional_stop_sessions[session_id] = runner_id
            await asyncio.sleep(_SHORT_BOUND_S * 4)
        finally:
            _intentional_stop_sessions.pop(session_id, None)
            await _disconnect(comm)

    # Only the explicit launch reached the host; the expired watchdog relaunched nothing.
    assert len(served) == 1
    assert _error_codes(store, session_id) == []
    conv = store.get_conversation(session_id)
    assert conv is not None
    assert RUNNER_AUTO_RELAUNCH_LABEL_KEY not in conv.labels
