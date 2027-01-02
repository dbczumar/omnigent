"""E2E: a Factory tool call the server refuses with HTTP 404 is reported as not run.

The runner's MCP proxy sends each Factory ``tools/call`` to ``POST /v1/factory/mcp`` on a
real server. A 404 on that first send means the server never ran the call, so the agent
must hear that the call didn't go through, and the ticket must be left as it was.

A TCP front door in front of the server answers the ``ticket_update`` POSTs with 404 and
forwards everything else. The proxy runs through the bridge's relay path, the same way a
Claude Code turn's tool call does.

Run with::

    .venv/bin/python -m pytest tests/e2e/test_factory_tool_call_refused_404_e2e.py -v
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import secrets
import subprocess
import sys
import tarfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest

from omnigent.harnesses.claude_native.bridge import _run_relay_tool
from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.runner.proxy_mcp_manager import ProxyMcpManager
from omnigent.spec.types import AgentSpec, MCPServerConfig
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.live_server import find_free_port
from tests._helpers.request_rate_limiter import (
    DoorRequest,
    RequestRateLimiter,
    server_error_response,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_HEALTH_TIMEOUT_S = 60.0
_TOOL = "ticket_update"
_FACTORY_TOOL = f"{FACTORY_MCP_SERVICE}__{_TOOL}"
_NOT_RUN_WORDING = "didn't go through"


@dataclass
class Server:
    """A real omnigent server subprocess and its HTTP client."""

    base_url: str
    db_uri: str
    http: httpx.Client


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    port = find_free_port()
    db_uri = f"sqlite:///{tmp_path / 'server.db'}"
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "PATH": os.path.dirname(sys.executable) + ":/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": str(home),
        "TMPDIR": str(tmp_path),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "PYTHONPATH": str(REPO_ROOT),
        "OMNIGENT_FEATURES": "factory",
        "OMNIGENT_SKIP_WEB_UI": "true",
    }
    log = (tmp_path / "server.log").open("w")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "omnigent.cli",
            "server",
            "--port",
            str(port),
            "--database-uri",
            db_uri,
            "--artifact-location",
            str(tmp_path / "artifacts"),
        ],
        env=env,
        cwd=tmp_path,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + _HEALTH_TIMEOUT_S
        while True:
            if process.poll() is not None:
                raise RuntimeError((tmp_path / "server.log").read_text()[-4000:])
            try:
                if httpx.get(f"{base_url}/health", timeout=2).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.25)
        served = Server(base_url, db_uri, httpx.Client(base_url=base_url, timeout=30))
        yield served
        served.http.close()
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()


def _agent_bundle() -> bytes:
    """A minimal agent bundle: a session needs one to start in a project."""
    config = json.dumps(
        {
            "spec_version": 1,
            "name": "refused-calls",
            "llm": {"model": "refused-calls", "connection": {"api_key": "test-key"}},
            "executor": {"type": "omnigent", "config": {"harness": "claude-sdk"}},
        }
    ).encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("config.yaml")
        info.size = len(config)
        archive.addfile(info, io.BytesIO(config))
    return buffer.getvalue()


def _session_in(server: Server, project_id: str) -> dict[str, str]:
    """A session filed in *project_id*, and the headers its tool bridge sends."""
    created = server.http.post(
        "/v1/sessions",
        data={"metadata": json.dumps({"title": "front desk", "project_id": project_id})},
        files={"bundle": ("agent.tar.gz", _agent_bundle(), "application/gzip")},
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["session_id"]
    token = secrets.token_urlsafe(16)
    SqlAlchemyConversationStore(server.db_uri).set_runner_id(
        session_id, token_bound_runner_id(token)
    )
    return {"X-Omnigent-Session-Id": session_id, RUNNER_TUNNEL_TOKEN_HEADER: token}


def _tool(server: Server, session: dict[str, str], tool: str, **arguments: Any) -> str:
    """Call *tool* directly on the server, for setup and checks."""
    response = server.http.post(
        "/v1/factory/mcp",
        headers=session,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result
    return str(result["content"][0]["text"])


def _is_factory_call(request: DoorRequest, tool: str) -> bool:
    """Whether *request* is a Factory ``tools/call`` for *tool*."""
    if request.method != "POST" or request.path != "/v1/factory/mcp":
        return False
    try:
        payload = json.loads(request.body or b"{}")
    except ValueError:
        return False
    params = payload.get("params") if isinstance(payload, dict) else None
    return isinstance(params, dict) and params.get("name") == tool


def _refuse_every_call(tool: str) -> Callable[[DoorRequest], bool]:
    return lambda request: _is_factory_call(request, tool)


def _refuse_first_call(tool: str) -> Callable[[DoorRequest], bool]:
    """Refuse the first matching call only; later ones reach the server."""
    seen = 0

    def matcher(request: DoorRequest) -> bool:
        nonlocal seen
        if not _is_factory_call(request, tool):
            return False
        seen += 1
        return seen == 1

    return matcher


@contextmanager
def _event_loop_thread() -> Iterator[asyncio.AbstractEventLoop]:
    """An event loop on its own thread, as the bridge's relay runs its executor on."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=10)
        loop.close()


def _relay_executor(
    proxy: ProxyMcpManager, spec: AgentSpec
) -> Callable[[str, dict[str, Any]], Any]:
    """The relay's executor: the proxy's call, decoded the way the runner relay decodes it."""

    async def run(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        text = await proxy.call_tool(spec, name, arguments)
        try:
            return dict(json.loads(text))
        except json.JSONDecodeError:
            return {"result": text}

    return run


def _ticket_stage(server_: Server, session: dict[str, str], ticket_id: str) -> str:
    ticket = json.loads(_tool(server_, session, "ticket_get", ticket_id=ticket_id))
    return str(ticket["stage_id"])


def _run_refused_call(
    door: RequestRateLimiter, session: dict[str, str], ticket_id: str
) -> dict[str, Any]:
    """Make the ``ticket_update`` through the proxy and the relay, as a turn's tool call."""
    spec = AgentSpec(
        spec_version=1,
        name="factory-404-agent",
        mcp_servers=[MCPServerConfig(name=FACTORY_MCP_SERVICE, transport="registry")],
    )
    with _event_loop_thread() as loop:

        async def make_proxy() -> ProxyMcpManager:
            client = httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{door.port}", headers=session, timeout=30
            )
            return ProxyMcpManager(session["X-Omnigent-Session-Id"], client)

        proxy = asyncio.run_coroutine_threadsafe(make_proxy(), loop).result(timeout=10)
        executor = _relay_executor(proxy, spec)
        return _run_relay_tool(
            executor,
            loop,
            _FACTORY_TOOL,
            {"ticket_id": ticket_id, "stage_id": "done"},
        )


def _project_with_ticket(server_: Server) -> tuple[str, str]:
    project = server_.http.post(
        "/v1/projects", json={"name": "Refused calls", "config": {"host_type": "managed"}}
    )
    assert project.status_code == 200, project.text
    project_id = project.json()["id"]
    enabled = server_.http.put(f"/v1/projects/{project_id}/factory", json={"enabled": True})
    assert enabled.status_code == 200, enabled.text
    filed = server_.http.post(
        f"/v1/projects/{project_id}/tickets", json={"title": "Refused update"}
    )
    assert filed.status_code == 200, filed.text
    return project_id, filed.json()["id"]


def _door(
    server_: Server, response: bytes, matcher: Callable[[DoorRequest], bool], window_s: float
) -> RequestRateLimiter:
    parsed = urlparse(server_.base_url)
    assert parsed.hostname is not None and parsed.port is not None
    door = RequestRateLimiter(
        parsed.hostname,
        parsed.port,
        retry_after_s=1,
        window_s=window_s,
        response=response,
    )
    door.arm(matcher)
    return door


def test_a_refused_factory_call_is_reported_not_run_and_leaves_the_ticket(
    server: Server,
) -> None:
    _project_id, ticket_id = _project_with_ticket(server)
    session = _session_in(server, _project_id)
    before = _ticket_stage(server, session, ticket_id)
    assert before != "done"

    door = _door(
        server,
        server_error_response(404, "Not Found"),
        _refuse_every_call(_TOOL),
        window_s=60.0,
    )
    try:
        result = _run_refused_call(door, session, ticket_id)
        attempts = door.requests()
    finally:
        door.close()

    text = json.dumps(result)
    assert result.get("isError") is True, text
    assert _NOT_RUN_WORDING in text, text
    assert "Completion is unknown" not in text, text
    # One send and one retry, both refused; the server never ran either.
    assert len(attempts) == 2, attempts
    assert _ticket_stage(server, session, ticket_id) == before


def test_a_factory_call_refused_once_with_404_succeeds_on_the_retry(
    server: Server,
) -> None:
    project_id, ticket_id = _project_with_ticket(server)
    session = _session_in(server, project_id)

    door = _door(
        server,
        server_error_response(404, "Not Found"),
        _refuse_first_call(_TOOL),
        window_s=60.0,
    )
    try:
        result = _run_refused_call(door, session, ticket_id)
        attempts = door.requests()
    finally:
        door.close()

    # The door saw only the refused send; the resend reached the server and ran the call.
    assert [a.limited for a in attempts] == [True], attempts
    assert not result.get("isError"), result
    assert _ticket_stage(server, session, ticket_id) == "done"
