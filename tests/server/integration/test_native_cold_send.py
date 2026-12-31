"""The first message to a Claude-native chat on a cold runner shows before Claude launches.

A runner that just came online launches Claude while it initializes the session,
which takes many seconds. The send is answered once its message is queued; the
launch and the forward run after, in order, and a failure is stored with the message.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.runtime import pending_inputs
from omnigent.server.routes._sessions.orchestration import native_send_queue
from tests._helpers.polling import poll_until_async
from tests.budgets import budget
from tests.server.integration.test_session_host_launch import (
    _connect_host,
    _host_app,
    _inline_launch_session,
    _NoopRunnerWS,
    _runner_hello,
    _wait_for_runner_connect_waiter,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture()
def app(runtime_init: None, db_uri: str, tmp_path: Path) -> FastAPI:
    """A server with host routes, so sessions launch on a connected host."""
    return _host_app(db_uri, tmp_path)


class _ColdRunner:
    """A runner whose session init (its Claude launch) waits until released."""

    def __init__(self, *, terminal_refused: bool = False, terminal_held: bool = False) -> None:
        self.launched = asyncio.Event()
        self.messages: list[str] = []
        self.terminal_refused = terminal_refused
        # Held: init leaves the terminal to the message, and the first ensure waits.
        self.terminal_held = terminal_held
        self.ensuring = asyncio.Event()
        self.terminal_up = asyncio.Event()
        self.client = httpx.AsyncClient(
            transport=httpx.MockTransport(self._handle), base_url="http://runner"
        )

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/v1/sessions":
            await self.launched.wait()
            if self.terminal_refused:
                return httpx.Response(503, json={"error": "starting"})
            return httpx.Response(
                201,
                json={
                    "session_init_protocol_version": 2,
                    "terminal_ready": not self.terminal_held,
                },
            )
        if request.method == "POST" and path.endswith("/resources/terminals"):
            if self.terminal_held:
                if not self.ensuring.is_set():
                    self.ensuring.set()
                    await self.terminal_up.wait()
                return httpx.Response(201, json={})
            return httpx.Response(
                500,
                json={"error": {"code": "native_terminal_start_failed", "message": "no claude"}},
            )
        if request.method == "POST" and path.endswith("/events"):
            content = json.loads(request.content)["content"]
            self.messages.append(content[0]["text"])
            return httpx.Response(202, json={"queued": True})
        return httpx.Response(200, json={})


@pytest.fixture()
async def cold_session(client: httpx.AsyncClient, app: FastAPI) -> AsyncIterator[tuple[str, str]]:
    """A Claude-native host session whose runner is offline until the first send."""
    comm = await _connect_host(app)
    session = await _inline_launch_session(client, comm, harness="claude-native")
    yield session["id"], session["runner_id"]
    pending_inputs.reset_for_tests()


def _route_to(monkeypatch: pytest.MonkeyPatch, session_id: str, runner: _ColdRunner) -> None:
    """Resolve no runner on the first lookup and *runner* once its tunnel is up."""
    from omnigent.server.routes import sessions as sessions_module

    calls = {"n": 0}

    async def get_runner_client(sid: str, router: object, **_kwargs: object) -> Any:
        del router
        assert sid == session_id
        calls["n"] += 1
        return None if calls["n"] == 1 else runner.client

    async def relay_ready(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr(sessions_module, "_get_runner_client", get_runner_client)
    monkeypatch.setattr(sessions_module, "_ensure_runner_relay_ready", relay_ready)


async def _send(client: httpx.AsyncClient, session_id: str, text: str) -> httpx.Response:
    return await client.post(
        f"/v1/sessions/{session_id}/events",
        json={"type": "message", "data": {"role": "user", "content": [_text(text)]}},
    )


def _text(text: str) -> dict[str, str]:
    return {"type": "input_text", "text": text}


async def _first_send(
    client: httpx.AsyncClient, app: FastAPI, session_id: str, runner_id: str, text: str
) -> httpx.Response:
    """Send while the runner is offline, then bring its tunnel up."""
    post = asyncio.create_task(_send(client, session_id, text))
    try:
        await _wait_for_runner_connect_waiter(app, runner_id)
        app.state.tunnel_registry.register(runner_id, _NoopRunnerWS(), _runner_hello())
        # Claude is still launching: the answer must not wait for it.
        return await asyncio.wait_for(asyncio.shield(post), budget(5.0))
    finally:
        if not post.done():
            post.cancel()
            await asyncio.gather(post, return_exceptions=True)


async def _stored_turn(client: httpx.AsyncClient, session_id: str) -> list[dict[str, Any]]:
    items = (await client.get(f"/v1/sessions/{session_id}/items")).json()["data"]
    return [item for item in items if item["type"] in {"message", "error"}]


async def _pending_ids(client: httpx.AsyncClient, session_id: str) -> list[str]:
    snapshot = (await client.get(f"/v1/sessions/{session_id}")).json()
    return [entry["pending_id"] for entry in snapshot.get("pending_inputs") or []]


async def test_cold_send_answers_before_claude_launches_then_delivers(
    client: httpx.AsyncClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    cold_session: tuple[str, str],
) -> None:
    session_id, runner_id = cold_session
    runner = _ColdRunner()
    _route_to(monkeypatch, session_id, runner)
    try:
        response = await _first_send(client, app, session_id, runner_id, "hi")
        assert response.status_code == 202, response.text
        pending_id = response.json()["pending_id"]
        assert await _pending_ids(client, session_id) == [pending_id]
        assert runner.messages == []

        runner.launched.set()
        await poll_until_async(lambda: runner.messages == ["hi"], timeout_s=budget(5.0))
        # The bubble stays until Claude's transcript mirrors the message back.
        assert await _pending_ids(client, session_id) == [pending_id]
    finally:
        runner.launched.set()
        await runner.client.aclose()


async def test_quick_sends_during_launch_keep_their_order(
    client: httpx.AsyncClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    cold_session: tuple[str, str],
) -> None:
    session_id, runner_id = cold_session
    runner = _ColdRunner()
    _route_to(monkeypatch, session_id, runner)
    try:
        first = await _first_send(client, app, session_id, runner_id, "first")
        second = await asyncio.wait_for(_send(client, session_id, "second"), budget(5.0))
        third = await asyncio.wait_for(_send(client, session_id, "third"), budget(5.0))
        assert [r.status_code for r in (first, second, third)] == [202, 202, 202]
        assert await _pending_ids(client, session_id) == [
            first.json()["pending_id"],
            second.json()["pending_id"],
            third.json()["pending_id"],
        ]

        runner.launched.set()
        await poll_until_async(lambda: len(runner.messages) == 3, timeout_s=budget(5.0))
        assert runner.messages == ["first", "second", "third"]
    finally:
        runner.launched.set()
        await runner.client.aclose()


@pytest.mark.parametrize("failure", ["terminal_refused", "relay_unavailable"])
async def test_failed_launch_is_stored_with_the_message(
    client: httpx.AsyncClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    cold_session: tuple[str, str],
    failure: str,
) -> None:
    from omnigent.server.routes import sessions as sessions_module

    session_id, runner_id = cold_session
    runner = _ColdRunner(terminal_refused=failure == "terminal_refused")
    _route_to(monkeypatch, session_id, runner)
    if failure == "relay_unavailable":

        async def relay_unavailable(*args: Any, **kwargs: Any) -> None:
            del args, kwargs
            raise OmnigentError(
                "Timed out waiting for runner stream relay to subscribe",
                code=ErrorCode.RUNNER_UNAVAILABLE,
            )

        monkeypatch.setattr(sessions_module, "_ensure_runner_relay_ready", relay_unavailable)
    expected = (
        "no claude"
        if failure == "terminal_refused"
        else "Timed out waiting for runner stream relay to subscribe"
    )
    try:
        response = await _first_send(client, app, session_id, runner_id, "hi")
        assert response.status_code == 202, response.text
        assert await _pending_ids(client, session_id) == [response.json()["pending_id"]]

        runner.launched.set()

        async with asyncio.timeout(budget(5.0)):
            while len(stored := await _stored_turn(client, session_id)) < 2:
                await asyncio.sleep(0.05)
        message, error = stored
        assert message["type"] == "message"
        assert message["content"][0]["text"] == "hi"
        assert error["type"] == "error"
        assert error["message"] == expected
        assert runner.messages == []
        assert await _pending_ids(client, session_id) == []
        snapshot = (await client.get(f"/v1/sessions/{session_id}")).json()
        assert snapshot["status"] == "failed"
    finally:
        runner.launched.set()
        await runner.client.aclose()


async def test_a_restart_stores_a_taken_message_it_did_not_deliver(
    client: httpx.AsyncClient,
    app: FastAPI,
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

    runner = _ColdRunner()
    try:
        async with app.router.lifespan_context(app):
            comm = await _connect_host(app)
            session = await _inline_launch_session(client, comm, harness="claude-native")
            session_id = session["id"]
            _route_to(monkeypatch, session_id, runner)
            response = await _first_send(client, app, session_id, session["runner_id"], "hi")
            assert response.status_code == 202, response.text
            assert await _pending_ids(client, session_id) == [response.json()["pending_id"]]
        # The server stopped while Claude was still launching.
        items = SqlAlchemyConversationStore(db_uri).list_items(session_id).data
        stored = [item for item in items if item.type in {"message", "error"}]
        assert [item.type for item in stored] == ["message", "error"]
        assert stored[0].data.content[0]["text"] == "hi"
        assert stored[1].data.message == (
            "The server restarted before this message reached the agent. Send it again."
        )
        assert pending_inputs.snapshot_for(session_id) == []
        runner.launched.set()
        await asyncio.sleep(0.1)
        assert runner.messages == []
    finally:
        runner.launched.set()
        await runner.client.aclose()
        pending_inputs.reset_for_tests()


async def test_an_input_sent_after_a_queued_message_waits_its_turn(
    client: httpx.AsyncClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    cold_session: tuple[str, str],
) -> None:
    # /btw is answered in an overlay, so it is delivered while its request waits.
    session_id, runner_id = cold_session
    runner = _ColdRunner(terminal_held=True)
    runner.launched.set()
    _route_to(monkeypatch, session_id, runner)
    first = asyncio.create_task(_send(client, session_id, "first"))
    side = None
    try:
        await _wait_for_runner_connect_waiter(app, runner_id)
        app.state.tunnel_registry.register(runner_id, _NoopRunnerWS(), _runner_hello())
        await asyncio.wait_for(runner.ensuring.wait(), budget(5.0))
        side = asyncio.create_task(_send(client, session_id, "/btw what changed?"))
        await asyncio.sleep(0.3)
        assert runner.messages == []

        runner.terminal_up.set()
        await poll_until_async(lambda: len(runner.messages) == 2, timeout_s=budget(5.0))
        assert runner.messages == ["first", "/btw what changed?"]
        assert (await asyncio.wait_for(side, budget(5.0))).is_success
    finally:
        runner.terminal_up.set()
        await asyncio.gather(first, *([side] if side else []), return_exceptions=True)
        await runner.client.aclose()


async def test_a_failure_after_the_forward_keeps_the_delivered_message(
    client: httpx.AsyncClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    cold_session: tuple[str, str],
) -> None:
    session_id, runner_id = cold_session
    runner = _ColdRunner()
    _route_to(monkeypatch, session_id, runner)
    mark_delivery_stage = pending_inputs.mark_delivery_stage

    def fail_after_forward(conversation_id: str, pending_id: str, stage: str) -> None:
        if stage == "forward_accepted":
            raise RuntimeError("bookkeeping failed")
        mark_delivery_stage(conversation_id, pending_id, stage)

    monkeypatch.setattr(pending_inputs, "mark_delivery_stage", fail_after_forward)
    try:
        response = await _first_send(client, app, session_id, runner_id, "hi")
        assert response.status_code == 202, response.text
        runner.launched.set()
        await poll_until_async(lambda: runner.messages == ["hi"], timeout_s=budget(5.0))
        await poll_until_async(
            lambda: not native_send_queue(app).busy(session_id), timeout_s=budget(5.0)
        )
        # Claude has the message: no failed copy, and its mirror clears the bubble.
        assert await _stored_turn(client, session_id) == []
        assert await _pending_ids(client, session_id) == [response.json()["pending_id"]]
    finally:
        runner.launched.set()
        await runner.client.aclose()


class _RunnerLostOnce(_ColdRunner):
    """A runner whose host restarts under the first message's terminal check."""

    def __init__(self, app: FastAPI, runner_id: str) -> None:
        super().__init__()
        self.app = app
        self.runner_id = runner_id
        self.ensures = 0

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/sessions":
            # Claude isn't up yet, so the message asks for its terminal.
            return httpx.Response(
                201, json={"session_init_protocol_version": 2, "terminal_ready": False}
            )
        if request.method == "POST" and request.url.path.endswith("/resources/terminals"):
            self.ensures += 1
            if self.ensures == 1:
                self.app.state.tunnel_registry.deregister(self.runner_id)
            if self.app.state.tunnel_registry.get(self.runner_id) is None:
                raise ConnectionError("tunnel closed before request completed")
            return httpx.Response(201, json={})
        return await super()._handle(request)


async def test_a_first_message_whose_host_restarts_under_it_is_delivered_once_it_is_back(
    client: httpx.AsyncClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    cold_session: tuple[str, str],
) -> None:
    from omnigent.server.routes._sessions import orchestration

    session_id, runner_id = cold_session
    runner = _RunnerLostOnce(app, runner_id)
    runner.launched.set()
    _route_to(monkeypatch, session_id, runner)
    # The old runner died with its host, so its reconnect wait runs out.
    monkeypatch.setattr(orchestration, "_NATIVE_TERMINAL_ENSURE_RECONNECT_GRACE_S", 0.2)
    try:
        response = await _first_send(client, app, session_id, runner_id, "hi")
        assert response.status_code == 202, response.text
        await poll_until_async(lambda: runner.ensures >= 1, timeout_s=budget(5.0))
        await asyncio.sleep(1.0)
        # The host is back and has started the runner again.
        app.state.tunnel_registry.register(runner_id, _NoopRunnerWS(), _runner_hello())

        await poll_until_async(lambda: runner.messages == ["hi"], timeout_s=budget(10.0))
        await poll_until_async(
            lambda: not native_send_queue(app).busy(session_id), timeout_s=budget(5.0)
        )
        assert [i for i in await _stored_turn(client, session_id) if i["type"] == "error"] == []
        assert len(await _pending_ids(client, session_id)) == 1
    finally:
        await runner.client.aclose()


async def test_a_message_sent_while_the_first_waits_for_its_host_goes_out_after_it(
    client: httpx.AsyncClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    cold_session: tuple[str, str],
) -> None:
    from omnigent.server.routes._sessions import orchestration

    session_id, runner_id = cold_session
    runner = _RunnerLostOnce(app, runner_id)
    runner.launched.set()
    _route_to(monkeypatch, session_id, runner)
    monkeypatch.setattr(orchestration, "_NATIVE_TERMINAL_ENSURE_RECONNECT_GRACE_S", 0.2)
    try:
        response = await _first_send(client, app, session_id, runner_id, "first")
        assert response.status_code == 202, response.text
        await poll_until_async(lambda: runner.ensures >= 1, timeout_s=budget(5.0))
        later = await _send(client, session_id, "second")
        assert later.status_code == 202, later.text
        # The runner stays away past the reconnect grace before it comes back.
        await asyncio.sleep(1.0)  # custom-lint: disable=sleep-then-assert -- an outage window
        app.state.tunnel_registry.register(runner_id, _NoopRunnerWS(), _runner_hello())

        await poll_until_async(lambda: len(runner.messages) == 2, timeout_s=budget(10.0))
        assert runner.messages == ["first", "second"]
        assert [i for i in await _stored_turn(client, session_id) if i["type"] == "error"] == []
    finally:
        await runner.client.aclose()
