"""A runner's tool call lands after a server restart that left its tunnel half-open.

When the server restarts behind something that keeps the runner's socket open, the
runner can't tell its tunnel is gone until silence detection fires, which takes up
to 120 s during a turn. Its tool calls reach the new server over plain HTTP all the
while, and the server has no tunnel to run them through.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import secrets
import time
from pathlib import Path

import httpx
import pytest

from omnigent.runner._entry import _RUNNER_VERSION, _on_tunnel_reconnect, create_app
from omnigent.runner.identity import OMNIGENT_INTERNAL_WS_ORIGIN, RUNNER_TUNNEL_TOKEN_HEADER
from omnigent.runner.proxy_mcp_manager import ProxyMcpManager
from omnigent.runner.transports.ws_tunnel.serve import serve_tunnel
from tests._helpers.live_server import isolated_process_env, terminate_process
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bind_session_runner, bundle_files, post_session_bundle
from tests.e2e.resilience.lab.events import EventLog
from tests.e2e.resilience.lab.proxy import FaultProxy, LoopThread, host_link

#: Beyond the server's 30 s wait for a reconnecting runner, and well inside the
#: runner's own silence timeout.
_CALL_BUDGET_S = 25.0


def _tag_tunnels_by_generation():
    """Tag each runner tunnel connection apart, so a fault can hold only the first."""
    generation = itertools.count(1)

    def classify(method: str, path: str) -> str:
        tag = host_link(method, path)
        return f"{tag}.g{next(generation)}" if tag == "runner.tunnel" else tag

    return classify


@pytest.mark.asyncio
@pytest.mark.timeout(240)
async def test_tool_call_lands_when_the_restarted_server_has_no_tunnel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = bundle_files(
        {
            "agent.yaml": json.dumps(
                {
                    "name": "half-open-tunnel",
                    "prompt": "Unused: this test runs no turn.",
                    "executor": {
                        "harness": "openai-agents",
                        "model": "unused",
                        "auth": {
                            "type": "api_key",
                            "api_key": "mock-key",
                            "base_url": "http://127.0.0.1:9/v1",
                        },
                    },
                }
            ).encode()
        }
    )
    cleanup = {"OMNIGENT_RUNNER_HOST_OWNS_GLOBAL_CLEANUP": "1"}
    token = secrets.token_urlsafe(24)
    with server_runner(tmp_path / "stack", server_env=cleanup, binding_token=token) as stack:
        loop = LoopThread("half-open-tunnel")
        loop.start()
        proxy = FaultProxy(
            "runner",
            ("127.0.0.1", stack.port),
            loop=loop,
            events=EventLog(),
            classify=_tag_tunnels_by_generation(),
        )
        proxy.start()
        try:
            env = isolated_process_env(
                stack.runner_home,
                {
                    **cleanup,
                    "RUNNER_SERVER_URL": proxy.url,
                    "OMNIGENT_RUNNER_ID": stack.runner_id,
                    "OMNIGENT_RUNNER_TUNNEL_BINDING_TOKEN": token,
                    "OMNIGENT_RUNNER_WORKSPACE": str(stack.workspace),
                },
                None,
            )
            for key in list(os.environ):
                if key.startswith("OMNIGENT") or key == "RUNNER_SERVER_URL":
                    monkeypatch.delenv(key, raising=False)
            for key, value in env.items():
                monkeypatch.setenv(key, value)
            app = create_app(auth_resolved=True)

            def runner_client() -> httpx.AsyncClient:
                return httpx.AsyncClient(
                    base_url=proxy.url,
                    headers={
                        "Origin": OMNIGENT_INTERNAL_WS_ORIGIN,
                        RUNNER_TUNNEL_TOKEN_HEADER: token,
                    },
                    timeout=httpx.Timeout(5.0, read=None),
                    trust_env=False,
                )

            async with (
                app.router.lifespan_context(app),
                runner_client() as server_client,
            ):
                tunnel = asyncio.create_task(
                    serve_tunnel(
                        app,
                        server_url=proxy.url,
                        runner_id=stack.runner_id,
                        runner_version=_RUNNER_VERSION,
                        tunnel_token=token,
                        on_reconnect=_on_tunnel_reconnect(app.state.catch_up_scan),
                    )
                )
                try:
                    await asyncio.to_thread(stack._wait_ready, runner=True)
                    with httpx.Client(
                        base_url=stack.base_url,
                        headers={"Origin": OMNIGENT_INTERNAL_WS_ORIGIN},
                        timeout=60,
                        trust_env=False,
                    ) as client:
                        created = await asyncio.to_thread(
                            post_session_bundle, client.post, "/v1/sessions", bundle
                        )
                        created.raise_for_status()
                        session_id = created.json()["session_id"]
                        await asyncio.to_thread(
                            bind_session_runner,
                            client.patch,
                            stack.base_url,
                            session_id,
                            stack.runner_id,
                        )

                    def manager() -> ProxyMcpManager:
                        # The runner's real proxy, as its tool relay builds it.
                        return ProxyMcpManager(
                            session_id,
                            server_client,
                            execution_registry=app.state.mcp_execution_registry,
                            reattach_client_factory=runner_client,
                        )

                    first = json.loads(
                        await manager().call_tool(
                            None, "sys_journal_write_note", {"body": "Started the work."}
                        )
                    )
                    assert "error" not in first, first

                    # The restart drops the server's side; the runner's socket stays open.
                    held = proxy.blackhole({"runner.tunnel.g1"})
                    try:
                        await asyncio.to_thread(terminate_process, stack.server)
                        await asyncio.to_thread(stack.start_server)
                        started = time.monotonic()
                        landed = json.loads(
                            await asyncio.wait_for(
                                manager().call_tool(
                                    None,
                                    "sys_journal_write_note",
                                    {"body": "Ran the tests."},
                                ),
                                timeout=_CALL_BUDGET_S,
                            )
                        )
                        elapsed = time.monotonic() - started
                    finally:
                        held.clear()
                    assert "error" not in landed, landed
                    print(f"tool call landed {elapsed:.1f}s after the restart")

                    with httpx.Client(
                        base_url=stack.base_url,
                        headers={"Origin": OMNIGENT_INTERNAL_WS_ORIGIN},
                        timeout=30,
                        trust_env=False,
                    ) as client:
                        journal = client.get(f"/v1/sessions/{session_id}/journal")
                        journal.raise_for_status()
                        # Exactly once: the resend reattached rather than ran it again.
                        assert journal.text.count("Ran the tests.") == 1, journal.text
                finally:
                    tunnel.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await tunnel
        finally:
            proxy.stop()
            loop.stop()
