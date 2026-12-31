"""A native chat's send reaches its harness without waiting on the server's item list.

Native harnesses take only the latest user input, so a scan of stored items for
side-chat summaries adds nothing they read. The scan sits on the request path, so
a slow item list would hold every send in a warm native session.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.harnesses.claude_native import bridge as claude_native_bridge
from omnigent.runner import app as runner_app
from omnigent.runner import create_runner_app
from omnigent.spec.types import AgentSpec, ExecutorSpec
from tests.budgets import budget
from tests.runner.conftest import _FakeProcessManager, _runner_client, _ScriptedHarnessClient, _sse
from tests.runner.helpers import NullServerClient

_DELIVERED = [
    _sse({"type": "response.created", "response": {"id": "resp_1"}}),
    _sse({"type": "response.completed", "response": {"id": "resp_1"}}),
]


class _StalledItemsServerClient(NullServerClient):
    """Answers the newest-item seed, but never answers a read of items after a cursor."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.stalled_reads = 0

    class _Items:
        status_code = 200
        is_success = True

        def json(self) -> dict[str, Any]:
            return {"data": [{"id": "item_seed", "type": "message"}], "has_more": False}

        def raise_for_status(self) -> None:
            pass

    async def get(self, url: str, **kwargs: Any) -> Any:
        params = kwargs.get("params") or {}
        if url.endswith("/items") and "after" in params:
            self.stalled_reads += 1
            await self.release.wait()
            raise httpx.ReadTimeout("item list never answered")
        if url.endswith("/items"):
            return self._Items()
        return await super().get(url, **kwargs)


@pytest.fixture(autouse=True)
def _quiet_pane(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def skip_terminal_launch(*_args: Any, **_kwargs: Any) -> bool:
        return True

    async def bridge_id(**_: Any) -> str:
        return "label-owned-bridge"

    monkeypatch.setattr(runner_app, "_launch_native_terminal", skip_terminal_launch)
    monkeypatch.setattr(runner_app, "_claude_native_bridge_id_for_session", bridge_id)
    monkeypatch.setattr(claude_native_bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(claude_native_bridge, "_BRIDGE_ROOT", tmp_path / "claude-native")
    monkeypatch.setattr(claude_native_bridge, "has_pending_user_prompt", lambda _: False)


def _message(text: str) -> dict[str, Any]:
    return {"type": "message", "content": [{"type": "input_text", "text": text}]}


async def _until(condition: Any) -> None:
    async with asyncio.timeout(budget(5)):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_warm_claude_native_send_does_not_wait_on_the_item_list() -> None:
    """The second send returns and reaches Claude while the item list never answers."""
    spec = AgentSpec(
        spec_version=1,
        name="t",
        executor=ExecutorSpec(type="omnigent", config={"harness": "claude-native"}),
    )

    async def resolver(agent_id: str, session_id: str | None = None) -> AgentSpec:
        return spec

    harness = _ScriptedHarnessClient(_DELIVERED)
    server = _StalledItemsServerClient()
    app = create_runner_app(
        process_manager=_FakeProcessManager(harness),  # type: ignore[arg-type]
        spec_resolver=resolver,
        server_client=server,  # type: ignore[arg-type]
    )
    sid = uuid.uuid4().hex
    try:
        async with _runner_client(app) as client:
            created = await client.post(
                "/v1/sessions", json={"session_id": sid, "agent_id": uuid.uuid4().hex}
            )
            assert created.status_code == 201
            first = await client.post(f"/v1/sessions/{sid}/events", json=_message("first"))
            assert first.status_code == 202
            await _until(
                lambda: len(harness.posted_bodies) == 1 and sid not in app.state.active_turns
            )

            async with asyncio.timeout(budget(3)):
                second = await client.post(f"/v1/sessions/{sid}/events", json=_message("second"))
            assert second.status_code == 202
            await _until(lambda: len(harness.posted_bodies) == 2)
            sent = harness.posted_bodies[1]["content"][-1]["content"][0]["text"]
            assert sent == "second"
            assert server.stalled_reads == 0, "a native send reads no items after a cursor"
    finally:
        server.release.set()
