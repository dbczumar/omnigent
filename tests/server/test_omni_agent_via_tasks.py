"""An agent's Tasks panel also lists the work of the agents it made, marked "via" them."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME
from omnigent.server.omni_agents import OmniAgentService
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import CAROL, _as, _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio


async def _file(client: Any, project_id: str, title: str) -> str:
    created = await client.post(
        f"/v1/projects/{project_id}/tickets", json={"title": title}, headers=HEADERS
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _tasks(client: Any, project_id: str, headers: dict[str, str]) -> dict[str, Any]:
    listed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": project_id}, headers=headers
    )
    assert listed.status_code == 200, listed.text
    return listed.json()


async def test_a_created_agents_tasks_show_on_its_creators_board_via_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a creator's Tasks panel lists its created agents' tasks "via" them, and only
    to people who can see the created agent."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        failed, made = await _call(
            client, _session(db_uri, omni_id, ALICE), AGENT_CREATE_TOOL_NAME, name="Deploys"
        )
        assert not failed, made
    finally:
        for undo in unregister:
            undo()
    unrelated_id = (
        OmniAgentService(SqlAlchemyProjectStore(db_uri)).create(ALICE, name="Research").id
    )
    activated = await client.post(f"/v1/omni-agents/{unrelated_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text

    own = await _file(client, omni_id, "Answer the release question")
    handed = await _file(client, made["id"], "Deploy the spring release")
    await _file(client, unrelated_id, "Someone else's work")

    body = await _tasks(client, omni_id, HEADERS)
    via = {row["id"]: row["via"] for row in body["data"]}
    assert via == {own: None, handed: "Deploys"}
    # Filing from the panel stays on the creator's own board.
    assert [entry["id"] for entry in body["projects"]] == [omni_id]

    # The created agent's own panel lists its work without a "via".
    deploys = await _tasks(client, made["id"], HEADERS)
    assert {row["id"]: row["via"] for row in deploys["data"]} == {handed: None}

    # Omni's Editor can't see the private Deploys, so its work stays hidden from them.
    carol = await _tasks(client, omni_id, _as(CAROL))
    assert [row["id"] for row in carol["data"]] == [own]
