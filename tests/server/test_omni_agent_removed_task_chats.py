"""A task opens in the person's thread with its agent; there are no per-task chat routes."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.ticket_store import EventActor
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)

pytestmark = pytest.mark.asyncio


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


def _task(client: Any, project_id: str, requester: str) -> str:
    factory = client._transport.app.state.factory
    ticket = factory.tickets.create_ticket(
        project_id,
        title="Rotate the deploy key",
        description="",
        stage_id="open",
        actor=EventActor(),
        labels=[{"key": TASK_LABEL_KEY, "value": ""}],
        requested_by=requester,
    )
    return str(ticket.id)


async def test_per_task_chat_routes_are_gone(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    opened = await client.get("/v1/omni-agents/omni", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    omni = str(opened.json()["id"])
    thread = await client.get(f"/v1/omni-agents/{omni}/thread", headers=_as(ALICE))
    assert thread.status_code == 200, thread.text
    task = _task(client, omni, ALICE)
    url = f"/v1/omni-agents/{omni}/tasks/{task}/chat"

    read = await client.get(url, headers=_as(ALICE))
    assert read.status_code in (404, 405), read.text
    claim = await client.put(url, json={"conversation_id": "conv_x"}, headers=_as(ALICE))
    assert claim.status_code in (404, 405), claim.text
