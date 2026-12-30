"""A warm Claude-native turn reaches Claude without waiting on MCP tool discovery.

Claude Code gets its MCP tools from the session's tool relay, not from per-turn
schemas. A slow Factory ``tools/list`` therefore must not sit between the
runner accepting a message and the message reaching the harness.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest

from omnigent.harnesses.claude_native.bridge import bridge_dir_for_bridge_id, prepare_bridge_dir
from omnigent.mcp_selection import FACTORY_MCP_PATH, FACTORY_MCP_SERVICE
from omnigent.runner import create_runner_app
from omnigent.runner.app import ResolvedSpec
from omnigent.spec.types import AgentSpec, ExecutorSpec, MCPServerConfig
from tests._helpers.polling import poll_until_async
from tests.budgets import budget
from tests.runner.conftest import (
    _FakeProcessManager,
    _runner_client,
    _ScriptedHarnessClient,
    _sse,
)
from tests.runner.helpers import NullServerClient


class _JsonResponse:
    """Minimal httpx-like response carrying a JSON body."""

    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body
        self.status_code = 200
        self.is_success = True
        self.text = json.dumps(body)
        self.headers = {"content-type": "application/json"}

    def json(self) -> dict[str, Any]:
        return self._body

    def raise_for_status(self) -> None:
        return None


class _FactoryServerClient(NullServerClient):
    """Server client whose Factory MCP route answers only while ``open`` is set."""

    def __init__(self) -> None:
        self.open = asyncio.Event()
        self.open.set()
        self.factory_calls = 0

    async def post(self, url: str, **kwargs: Any) -> Any:
        if url == FACTORY_MCP_PATH:
            self.factory_calls += 1
            await self.open.wait()
            return _JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "tools": [
                            {
                                "name": "ticket_get",
                                "description": "Read a ticket.",
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                }
            )
        return await super().post(url, **kwargs)


@pytest.mark.asyncio
async def test_warm_claude_native_turn_does_not_wait_for_factory_tools(tmp_path: Path) -> None:
    session_id = uuid.uuid4().hex
    bridge_dir = bridge_dir_for_bridge_id(session_id)
    prepare_bridge_dir(session_id, workspace=tmp_path)
    spec = AgentSpec(
        spec_version=1,
        name="claude",
        executor=ExecutorSpec(type="omnigent", config={"harness": "claude-native"}),
        mcp_servers=[MCPServerConfig(name=FACTORY_MCP_SERVICE, transport="registry")],
    )

    async def _resolver(agent_id: str, session_id: str | None = None) -> ResolvedSpec:
        """Resolve like a server bundle: a spec wrapped with its bundle dir."""
        del agent_id, session_id
        return ResolvedSpec(spec=spec, workdir=tmp_path)

    turn = [
        _sse({"type": "response.created", "response": {"id": "resp_1"}}),
        _sse({"type": "response.completed", "response": {"id": "resp_1"}}),
    ]
    harness = _ScriptedHarnessClient(turn * 2)
    server = _FactoryServerClient()
    app = create_runner_app(
        process_manager=_FakeProcessManager(harness),  # type: ignore[arg-type]
        spec_resolver=_resolver,
        server_client=server,  # type: ignore[arg-type]
    )

    def message(text: str) -> dict[str, Any]:
        return {
            "type": "message",
            "role": "user",
            "model": "claude-agent",
            "agent_id": "3a9725fd4de1720e83e53a632da41da8",
            "agent_revision": "bundle-1",
            "content": [{"type": "input_text", "text": text}],
        }

    try:
        async with _runner_client(app) as client:
            first = await client.post(f"/v1/sessions/{session_id}/events", json=message("one"))
            assert first.status_code == 202, first.text
            await poll_until_async(lambda: len(harness.posted_bodies) == 1, timeout_s=budget(10))
            await poll_until_async(
                lambda: session_id not in app.state.active_turns, timeout_s=budget(10)
            )

            # From here on Factory tools/list never answers.
            server.open.clear()
            calls_before = server.factory_calls
            second = await client.post(f"/v1/sessions/{session_id}/events", json=message("two"))
            assert second.status_code == 202, second.text
            await poll_until_async(lambda: len(harness.posted_bodies) == 2, timeout_s=budget(5))
            assert server.factory_calls == calls_before
    finally:
        server.open.set()
        shutil.rmtree(bridge_dir, ignore_errors=True)
