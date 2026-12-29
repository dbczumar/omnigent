"""A peek at an agent's thread reads it without opening it."""

from __future__ import annotations

from typing import Any

import pytest

from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    client_for,  # noqa: F401
)


async def _agent(client: Any, agent_id: str) -> dict[str, Any]:
    listed = await client.get("/v1/omni-agents", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    return next(agent for agent in listed.json()["data"] if agent["id"] == agent_id)


@pytest.mark.asyncio
async def test_a_peek_leaves_the_agent_unopened_and_off(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    created = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Deploys"})
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    before = await _agent(client, agent_id)

    peek = await client.get(f"/v1/omni-agents/{agent_id}/thread?peek=true", headers=HEADERS)
    assert peek.status_code == 200, peek.text
    assert peek.json() == {
        "object": "omni_agent.thread",
        "agent_id": agent_id,
        "conversation_id": None,
    }
    assert await _agent(client, agent_id) == before

    opened = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    assert await _agent(client, agent_id) != before
