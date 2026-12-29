"""Opening an agent's thread turns its board on, so the thread's chat launches with it."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.project_settings import (
    SqlAlchemyFactorySettingsStore,
    factory_enabled,
    factory_settings,
)
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)

pytestmark = pytest.mark.asyncio


async def test_opening_the_thread_activates_the_agents_board(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    assert agent["project_id"] == agent["id"]

    thread = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=HEADERS)
    assert thread.status_code == 200, thread.text
    assert thread.json()["conversation_id"] is None

    stored = SqlAlchemyProjectStore(db_uri).get(agent["id"], user_id=ALICE)
    assert stored is not None
    assert factory_enabled(stored.config)
    assert factory_settings(stored.config).get("mandate") == "Keep releases moving."
    assert SqlAlchemyFactorySettingsStore(db_uri).lead_exists(agent["id"])
    # Activation keeps the agent's own block.
    assert stored.config["omni_agent"]["instructions"] == "Keep releases moving."
