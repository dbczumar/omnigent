"""A new agent can find its Factory tools before a slow session route answers."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any

import httpx
import pytest

import omnigent.server.routes._sessions.helpers as session_helpers
from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.omni_agents.guidance import ALWAYS_LOAD_META_KEY, INTRODUCE_TOOL_NAME
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER
from omnigent.runner.proxy_mcp_manager import ProxyMcpManager
from omnigent.spec.types import AgentSpec, MCPServerConfig
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _session_of
from tests.server.test_omni_agent_sessions import _register

#: How long the session route waits for the agent's runner, which never connects here.
SLOW_ROUTE_S = 3.0


@pytest.mark.asyncio
async def test_introduce_is_listed_before_the_session_route_answers(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session_helpers, "_MCP_RUNNER_RECONNECT_GRACE_S", SLOW_ROUTE_S)
    client = client_for("factory")
    unregister = _register(client)
    try:
        created = await client.post("/v1/omni-agents", headers=HEADERS, json={})
        assert created.status_code == 200, created.text
        agent_id = created.json()["id"]
        activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        # The agent's session is bound to a runner that hasn't connected yet.
        session_id, token = _session_of(_agent_in(db_uri, agent_id))
        runner_client = httpx.AsyncClient(
            transport=client._transport,
            base_url=client.base_url,
            headers={
                **HEADERS,
                "X-Forwarded-Email": ALICE,
                RUNNER_TUNNEL_TOKEN_HEADER: token,
            },
        )
        spec = AgentSpec(
            spec_version=1,
            name="agent",
            mcp_servers=[
                MCPServerConfig(name=FACTORY_MCP_SERVICE, transport="registry"),
                MCPServerConfig(name="docs", transport="http", url="http://docs.invalid/mcp"),
            ],
        )
        started = monotonic()
        early, remaining = await ProxyMcpManager(session_id, runner_client).schemas_staged(spec)
        waited = monotonic() - started

        introduce = f"{FACTORY_MCP_SERVICE}__{INTRODUCE_TOOL_NAME}"
        listed = {schema["name"]: schema for schema in early.schemas}
        assert introduce in listed, sorted(listed)
        assert listed[introduce]["_meta"][ALWAYS_LOAD_META_KEY] is True
        assert waited < SLOW_ROUTE_S, waited
        assert remaining is not None and not remaining.done()

        # The full list follows once the session route gives up on the runner.
        full = await asyncio.wait_for(remaining, timeout=SLOW_ROUTE_S * 4)
        assert monotonic() - started >= SLOW_ROUTE_S
        assert introduce in full.tool_names
        await runner_client.aclose()
    finally:
        for undo in unregister:
            undo()
