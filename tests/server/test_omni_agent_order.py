"""People reorder their agents in the sidebar; the order is theirs and follows them."""

from __future__ import annotations

from typing import Any

import pytest

from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    client_for,  # noqa: F401
)

pytestmark = pytest.mark.asyncio

BOB = {"X-Forwarded-Email": "bob@example.com"}


async def _names(client: Any, headers: dict[str, str]) -> list[str]:
    listed = await client.get("/v1/omni-agents", headers=headers)
    assert listed.status_code == 200, listed.text
    return [agent["name"] for agent in listed.json()["data"] if not agent.get("shared")]


async def test_saved_agent_order_lists_after_omni_and_new_agents_append(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    ids = {}
    for name in ("Deploys", "Triage", "Docs"):
        created = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": name})
        assert created.status_code == 200, created.text
        ids[name] = created.json()["id"]
    assert (await _names(client, HEADERS))[0] == "Omni"

    saved = await client.put(
        "/v1/omni-agents/order",
        headers=HEADERS,
        json={"ordered_agent_ids": [ids["Docs"], ids["Deploys"]]},
    )
    assert saved.status_code == 204, saved.text
    # Unranked agents follow the ranked ones.
    assert await _names(client, HEADERS) == ["Omni", "Docs", "Deploys", "Triage"]

    created = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Later"})
    assert created.status_code == 200, created.text
    assert (await _names(client, HEADERS))[:3] == ["Omni", "Docs", "Deploys"]
    assert sorted((await _names(client, HEADERS))[3:]) == ["Later", "Triage"]

    # Another person's list keeps its own order.
    await client.post("/v1/omni-agents", headers=BOB, json={"name": "Bob's"})
    assert await _names(client, BOB) == ["Omni", "Bob's"]


async def test_agent_order_rejects_omni_and_agents_that_are_not_the_callers(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    mine = (await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Mine"})).json()
    theirs = (await client.post("/v1/omni-agents", headers=BOB, json={"name": "Theirs"})).json()
    omni = next(
        agent
        for agent in (await client.get("/v1/omni-agents", headers=HEADERS)).json()["data"]
        if agent.get("builtin") == "omni"
    )
    for ids in ([theirs["id"]], [omni["id"], mine["id"]], [mine["id"], mine["id"]]):
        rejected = await client.put(
            "/v1/omni-agents/order", headers=HEADERS, json={"ordered_agent_ids": ids}
        )
        assert rejected.status_code == 400, rejected.text
